import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:http/http.dart' as http;
import 'package:timezone/data/latest_all.dart' as tz;
import 'package:timezone/timezone.dart' as tz;
import 'local_storage_service.dart';

/// Represents a scheduled medication dose prompt
class MedicationReminderItem {
  final String medicationId;
  final String medicineName;
  final String dosage;
  final String scheduledTime; // e.g. "08:00 AM" or "14:30"
  final String? instructions;
  final int snoozeCount;

  const MedicationReminderItem({
    required this.medicationId,
    required this.medicineName,
    required this.dosage,
    required this.scheduledTime,
    this.instructions,
    this.snoozeCount = 0,
  });

  Map<String, dynamic> toMap() {
    return {
      'medication_id': medicationId,
      'medicine_name': medicineName,
      'dosage': dosage,
      'scheduled_time': scheduledTime,
      'instructions': instructions,
      'snooze_count': snoozeCount,
    };
  }

  factory MedicationReminderItem.fromMap(Map<String, dynamic> map) {
    return MedicationReminderItem(
      medicationId: map['medication_id']?.toString() ?? '',
      medicineName: map['medicine_name']?.toString() ?? 'മരുന്ന്',
      dosage: map['dosage']?.toString() ?? '',
      scheduledTime: map['scheduled_time']?.toString() ?? '',
      instructions: map['instructions']?.toString(),
      snoozeCount: (map['snooze_count'] as num?)?.toInt() ?? 0,
    );
  }

  String get malayalamPrompt {
    final instrText = (instructions != null && instructions!.trim().isNotEmpty)
        ? " ($instructions)"
        : "";
    return "ഇപ്പോൾ $medicineName $dosage$instrText കഴിക്കാനുള്ള സമയമായി. മരുന്ന് കഴിച്ചോ?";
  }
}

/// Comprehensive Medication Reminder Service for ElderCare Copilot.
/// Supports:
/// - Scheduling local notifications via `flutter_local_notifications` and `zonedSchedule`
/// - Foreground proactive triggers synchronized with Malayalam TTS and robot animations
/// - Non-overlapping concurrency protection during active speech/listening
/// - Background/closed app notification tap handling
/// - Accessible response logging: Taken (കഴിച്ചു), Remind Later (പിന്നീട്), Not Taken (കഴിച്ചില്ല)
/// - Offline reminders, app restarts, schedule edits, cancellations, and duplicate prevention
class MedicationReminderService {
  MedicationReminderService._internal();
  static final MedicationReminderService instance = MedicationReminderService._internal();

  final FlutterLocalNotificationsPlugin _notificationsPlugin =
      FlutterLocalNotificationsPlugin();

  bool _isInitialized = false;
  Timer? _foregroundCheckTimer;
  StreamSubscription<MedicationReminderItem>? _internalSubscription;

  // Single broadcast stream controller for reminders
  final StreamController<MedicationReminderItem> _reminderStreamController =
      StreamController<MedicationReminderItem>.broadcast();
  Stream<MedicationReminderItem> get reminderStream => _reminderStreamController.stream;

  // Active reminder queue if user is currently speaking/listening
  final List<MedicationReminderItem> _pendingReminderQueue = [];
  List<MedicationReminderItem> get pendingReminders => List.unmodifiable(_pendingReminderQueue);

  // Callback to check if host UI conversation is currently busy
  bool Function()? isConversationBusy;

  // Callback to provide active elderId
  String Function()? activeElderIdProvider;

  // Callback for foreground reminder triggers
  void Function(MedicationReminderItem)? onForegroundReminderTriggered;

  // Track fired reminders in current day to avoid double-firing
  final Set<String> _recentlyTriggeredKeys = {};

  void _dispatchReminder(MedicationReminderItem item) {
    _reminderStreamController.add(item);
    if (onForegroundReminderTriggered != null) {
      onForegroundReminderTriggered!(item);
    }
  }

  // ---------------------------------------------------------------------------
  // TIME PARSING & TIMEZONE OCCURRENCE HELPERS
  // ---------------------------------------------------------------------------

  /// Parses 12h ("08:00 AM", "8:00AM", "2:30 PM") and 24h ("08:00", "14:30") strings
  static (int hour, int minute)? parseTime(String timeStr) {
    final clean = timeStr.trim().toUpperCase().replaceAll(' ', '');

    // Case 1: 24-hour format: "HH:mm" or "H:mm"
    final match24 = RegExp(r'^(\d{1,2}):(\d{2})$').firstMatch(clean);
    if (match24 != null) {
      final h = int.tryParse(match24.group(1)!) ?? -1;
      final m = int.tryParse(match24.group(2)!) ?? -1;
      if (h >= 0 && h < 24 && m >= 0 && m < 60) {
        return (h, m);
      }
    }

    // Case 2: 12-hour format: "HH:mmAM/PM" or "H:mmAM/PM"
    final match12 = RegExp(r'^(\d{1,2}):(\d{2})(AM|PM)$').firstMatch(clean);
    if (match12 != null) {
      int h = int.tryParse(match12.group(1)!) ?? -1;
      final m = int.tryParse(match12.group(2)!) ?? -1;
      final period = match12.group(3)!;
      if (h >= 1 && h <= 12 && m >= 0 && m < 60) {
        if (period == 'PM' && h < 12) h += 12;
        if (period == 'AM' && h == 12) h = 0;
        return (h, m);
      }
    }
    return null;
  }

  /// Ensures timezone database is initialized with local location
  static void ensureTimezoneInitialized() {
    try {
      if (tz.timeZoneDatabase.locations.isEmpty) {
        tz.initializeTimeZones();
      }
      final now = DateTime.now();
      tz.Location? localLoc;
      try {
        localLoc = tz.getLocation('Asia/Kolkata');
      } catch (_) {
        for (final loc in tz.timeZoneDatabase.locations.values) {
          if (loc.currentTimeZone.offset == now.timeZoneOffset) {
            localLoc = loc;
            break;
          }
        }
      }
      if (localLoc != null) {
        tz.setLocalLocation(localLoc);
        debugPrint("[MedicationReminder] Local timezone set to: ${localLoc.name} (${now.timeZoneOffset})");
      }
    } catch (e) {
      debugPrint("[MedicationReminder] ensureTimezoneInitialized error: $e");
    }
  }

  /// Calculates the next occurrence of a daily scheduled time as a TZDateTime
  static tz.TZDateTime calculateNextOccurrence(String timeStr, {DateTime? from}) {
    ensureTimezoneInitialized();
    final parsed = parseTime(timeStr);
    final base = from != null ? tz.TZDateTime.from(from, tz.local) : tz.TZDateTime.now(tz.local);
    if (parsed == null) {
      debugPrint("[MedicationReminder] Unparseable time string '$timeStr', defaulting to +1 min");
      return base.add(const Duration(minutes: 1));
    }
    final (hour, minute) = parsed;
    var scheduled = tz.TZDateTime(tz.local, base.year, base.month, base.day, hour, minute);
    if (scheduled.isBefore(base)) {
      scheduled = scheduled.add(const Duration(days: 1));
    }
    return scheduled;
  }

  // ---------------------------------------------------------------------------
  // INITIALIZATION
  // ---------------------------------------------------------------------------

  Future<void> initialize({
    void Function(MedicationReminderItem)? onForegroundReminder,
    bool Function()? conversationBusyChecker,
    String Function()? activeElderIdProvider,
  }) async {
    isConversationBusy = conversationBusyChecker;
    this.activeElderIdProvider = activeElderIdProvider;
    onForegroundReminderTriggered = onForegroundReminder;

    if (_isInitialized) return;

    // 1. Initialize timezone database and select local location
    try {
      tz.initializeTimeZones();
      final now = DateTime.now();
      tz.Location? localLoc;
      try {
        localLoc = tz.getLocation('Asia/Kolkata');
      } catch (_) {
        for (final loc in tz.timeZoneDatabase.locations.values) {
          if (loc.currentTimeZone.offset == now.timeZoneOffset) {
            localLoc = loc;
            break;
          }
        }
      }
      if (localLoc != null) {
        tz.setLocalLocation(localLoc);
        debugPrint("[MedicationReminder] Timezone initialized to ${localLoc.name} (offset: ${now.timeZoneOffset})");
      } else {
        debugPrint("[MedicationReminder] Timezone initialized using default local: ${tz.local.name}");
      }
    } catch (e) {
      debugPrint("[MedicationReminder] Timezone initialization error: $e");
    }

    // 2. Platform-specific initialization settings
    const androidSettings = AndroidInitializationSettings('@mipmap/ic_launcher');
    const darwinSettings = DarwinInitializationSettings(
      requestAlertPermission: true,
      requestBadgePermission: true,
      requestSoundPermission: true,
    );
    const linuxSettings = LinuxInitializationSettings(defaultActionName: 'Open');

    const initSettings = InitializationSettings(
      android: androidSettings,
      iOS: darwinSettings,
      macOS: darwinSettings,
      linux: linuxSettings,
    );

    try {
      await _notificationsPlugin.initialize(
        settings: initSettings,
        onDidReceiveNotificationResponse: (NotificationResponse response) {
          final payload = response.payload;
          if (payload != null && payload.isNotEmpty) {
            debugPrint("[MedicationReminder] onDidReceiveNotificationResponse payload: $payload");
            _handleNotificationPayload(payload);
          }
        },
      );

      // Create Android Notification Channel with Importance.max for heads-up alerts
      if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
        final androidImpl = _notificationsPlugin.resolvePlatformSpecificImplementation<
            AndroidFlutterLocalNotificationsPlugin>();
        if (androidImpl != null) {
          const channel = AndroidNotificationChannel(
            'medication_reminders',
            'മരുന്ന് ഓർമ്മപ്പെടുത്തലുകൾ (Medication Reminders)',
            description: 'കൃത്യസമയത്ത് മരുന്ന് കഴിക്കാനുള്ള ഓർമ്മപ്പെടുത്തലുകൾ',
            importance: Importance.max,
            playSound: true,
            enableVibration: true,
          );
          await androidImpl.createNotificationChannel(channel);
          debugPrint("[MedicationReminder] Android notification channel created: ${channel.id}");
        }
      }
    } catch (e) {
      debugPrint("[MedicationReminder] MedicationReminderService plugin init exception: $e");
    }

    _isInitialized = true;

    // Start background/foreground periodic schedule evaluator (every 15 seconds)
    _startForegroundEvaluator();

    // Check if app was launched via tapping a notification while terminated
    try {
      final launchDetails = await _notificationsPlugin.getNotificationAppLaunchDetails();
      if (launchDetails != null && launchDetails.didNotificationLaunchApp) {
        final payload = launchDetails.notificationResponse?.payload;
        if (payload != null && payload.isNotEmpty) {
          debugPrint("[MedicationReminder] App launched from notification: $payload");
          Future.delayed(const Duration(milliseconds: 1200), () {
            _handleNotificationPayload(payload);
          });
        }
      }
    } catch (e) {
      debugPrint("[MedicationReminder] Error checking notification launch details: $e");
    }
  }

  /// Requests notification permissions for Android 13+ and iOS
  Future<bool> requestPermissions() async {
    try {
      if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
        final androidImpl = _notificationsPlugin
            .resolvePlatformSpecificImplementation<
                AndroidFlutterLocalNotificationsPlugin>();
        if (androidImpl != null) {
          final notifGranted = await androidImpl.requestNotificationsPermission();
          final alarmGranted = await androidImpl.requestExactAlarmsPermission();
          debugPrint("[MedicationReminder] Android permissions - notifications: $notifGranted, exact alarms: $alarmGranted");
          return notifGranted ?? true;
        }
      } else if (!kIsWeb && (defaultTargetPlatform == TargetPlatform.iOS ||
          defaultTargetPlatform == TargetPlatform.macOS)) {
        final darwinImpl = _notificationsPlugin
            .resolvePlatformSpecificImplementation<
                IOSFlutterLocalNotificationsPlugin>();
        if (darwinImpl != null) {
          final granted = await darwinImpl.requestPermissions(
            alert: true,
            badge: true,
            sound: true,
          );
          debugPrint("[MedicationReminder] iOS/macOS permissions: $granted");
          return granted ?? true;
        }
      }
    } catch (e) {
      debugPrint("[MedicationReminder] requestPermissions error: $e");
    }
    return true;
  }

  // ---------------------------------------------------------------------------
  // PAYLOAD PARSER & DISPATCHER
  // ---------------------------------------------------------------------------

  void _handleNotificationPayload(String payload) {
    try {
      final map = jsonDecode(payload) as Map<String, dynamic>;
      final item = MedicationReminderItem.fromMap(map);
      debugPrint("[MedicationReminder] Notification tapped payload received for ${item.medicineName}");

      // If active conversation is running, queue it gracefully
      if (isConversationBusy != null && isConversationBusy!()) {
        queuePendingReminder(item);
      } else {
        _dispatchReminder(item);
      }
    } catch (e) {
      debugPrint("[MedicationReminder] Failed to parse notification payload: $e");
    }
  }

  // ---------------------------------------------------------------------------
  // DETERMINISTIC NOTIFICATION ID GENERATOR (PREVENTS DUPLICATES)
  // ---------------------------------------------------------------------------

  static int generateNotificationId(String medId, String timeStr) {
    final combined = '$medId::$timeStr';
    return (combined.hashCode & 0x7FFFFFFF) % 1000000;
  }

  // ---------------------------------------------------------------------------
  // REMINDER SCHEDULING (ANDROID NOTIFICATIONS & FOREGROUND EVALUATION)
  // ---------------------------------------------------------------------------

  /// Reschedules all active medication reminders for the elder (e.g., on app start/restart)
  Future<void> rescheduleAllActiveReminders(String elderId) async {
    final meds = await LocalStorageService.getMedications(elderId);
    final now = DateTime.now();
    debugPrint("[MedicationReminder] Rescheduling all active reminders for elder: $elderId (${meds.length} medications)");

    for (final med in meds) {
      final medId = med['id']?.toString() ?? '';
      final name = med['name']?.toString() ?? 'മരുന്ന്';
      final dosage = med['dosage']?.toString() ?? '';
      final instructions = med['instructions']?.toString();
      final schedules = med['schedules'] as List<dynamic>? ?? [];

      for (final s in schedules) {
        String? timeStr;
        if (s is Map) {
          timeStr = s['time']?.toString() ?? s['time_of_day']?.toString();
        } else if (s is String) {
          timeStr = s;
        }

        if (timeStr != null && timeStr.isNotEmpty) {
          final reminder = MedicationReminderItem(
            medicationId: medId,
            medicineName: name,
            dosage: dosage,
            scheduledTime: timeStr,
            instructions: instructions,
          );

          await scheduleLocalNotification(reminder);
        }
      }
    }
    debugPrint("[MedicationReminder] Rescheduled ${meds.length} medications for elder $elderId at ${now.toIso8601String()}");
  }

  /// Schedules a system tray local notification for a medication reminder using zonedSchedule
  Future<void> scheduleLocalNotification(MedicationReminderItem item) async {
    if (kIsWeb) {
      debugPrint("[MedicationReminder] Web platform: skipping native OS notification for ${item.medicineName}");
      return;
    }

    final notifId = generateNotificationId(item.medicationId, item.scheduledTime);
    final payloadJson = jsonEncode(item.toMap());

    const androidDetails = AndroidNotificationDetails(
      'medication_reminders',
      'മരുന്ന് ഓർമ്മപ്പെടുത്തലുകൾ (Medication Reminders)',
      channelDescription: 'കൃത്യസമയത്ത് മരുന്ന് കഴിക്കാനുള്ള ഓർമ്മപ്പെടുത്തലുകൾ',
      importance: Importance.max,
      priority: Priority.high,
      ticker: 'മരുന്ന് ഓർമ്മപ്പെടുത്തൽ',
      playSound: true,
      enableVibration: true,
      fullScreenIntent: true,
      styleInformation: BigTextStyleInformation(''),
    );

    const darwinDetails = DarwinNotificationDetails(
      presentAlert: true,
      presentBadge: true,
      presentSound: true,
    );

    const notificationDetails = NotificationDetails(
      android: androidDetails,
      iOS: darwinDetails,
      macOS: darwinDetails,
    );

    try {
      final scheduledDate = calculateNextOccurrence(item.scheduledTime);
      debugPrint("[MedicationReminder] Scheduling local notification (ID: $notifId) for ${item.medicineName} at $scheduledDate");

      await _notificationsPlugin.zonedSchedule(
        id: notifId,
        title: '💊 മരുന്ന് കഴിക്കാനുള്ള സമയമായി!',
        body: '${item.medicineName} (${item.dosage}) കഴിക്കാൻ സമയമായി. ഇവിടെ തൊടൂ.',
        scheduledDate: scheduledDate,
        notificationDetails: notificationDetails,
        androidScheduleMode: AndroidScheduleMode.exactAllowWhileIdle,
        matchDateTimeComponents: DateTimeComponents.time,
        payload: payloadJson,
      );
      debugPrint("[MedicationReminder] Notification scheduled successfully for ${item.medicineName} at $scheduledDate");
    } catch (e) {
      debugPrint("[MedicationReminder] Local notification scheduling error: $e");
    }
  }

  /// Cancels scheduled local notification for a specific medication slot
  Future<void> cancelReminder(String medicationId, String timeStr) async {
    final notifId = generateNotificationId(medicationId, timeStr);
    try {
      await _notificationsPlugin.cancel(id: notifId);
      debugPrint("[MedicationReminder] Cancelled notification ID: $notifId for med: $medicationId ($timeStr)");
    } catch (e) {
      debugPrint("[MedicationReminder] Cancel notification error: $e");
    }
  }

  /// Cancels all notifications for a medication
  Future<void> cancelAllForMedication(String medicationId) async {
    try {
      for (int i = 0; i < 24; i++) {
        final id = (medicationId.hashCode ^ i).abs() % 1000000;
        await _notificationsPlugin.cancel(id: id);
      }
      debugPrint("[MedicationReminder] Cancelled all notifications for med: $medicationId");
    } catch (e) {
      debugPrint("[MedicationReminder] Cancel all notifications error: $e");
    }
  }

  // ---------------------------------------------------------------------------
  // SNOOZE / REMIND LATER (REPEATED REMINDERS)
  // ---------------------------------------------------------------------------

  /// Schedules a snooze reminder (defaults to 10 minutes from now)
  Future<void> snoozeReminder(
    MedicationReminderItem item, {
    int minutes = 10,
  }) async {
    final now = DateTime.now().add(Duration(minutes: minutes));
    final snoozedTimeStr = "${now.hour.toString().padLeft(2, '0')}:${now.minute.toString().padLeft(2, '0')}";
    final snoozedItem = MedicationReminderItem(
      medicationId: item.medicationId,
      medicineName: item.medicineName,
      dosage: item.dosage,
      scheduledTime: snoozedTimeStr,
      instructions: item.instructions,
      snoozeCount: item.snoozeCount + 1,
    );

    debugPrint("[MedicationReminder] Snoozing reminder for ${item.medicineName} by $minutes min (new time: $snoozedTimeStr)");

    // 1. One-shot delayed timer for foreground app
    Timer(Duration(minutes: minutes), () {
      triggerReminder(snoozedItem);
    });

    // 2. Scheduled local notification for background app
    if (!kIsWeb) {
      final snoozeNotifId = generateNotificationId(item.medicationId, 'snooze_${DateTime.now().millisecondsSinceEpoch}');
      final payloadJson = jsonEncode(snoozedItem.toMap());
      final scheduledDate = tz.TZDateTime.now(tz.local).add(Duration(minutes: minutes));

      const androidDetails = AndroidNotificationDetails(
        'medication_reminders',
        'മരുന്ന് ഓർമ്മപ്പെടുത്തലുകൾ (Medication Reminders)',
        channelDescription: 'വീണ്ടും ഓർമ്മിപ്പിക്കുന്നു',
        importance: Importance.max,
        priority: Priority.high,
        playSound: true,
        enableVibration: true,
      );

      try {
        await _notificationsPlugin.zonedSchedule(
          id: snoozeNotifId,
          title: '⏰ വീണ്ടും ഓർമ്മിപ്പിക്കുന്നു: ${item.medicineName}',
          body: 'അപ്പൂപ്പാ, ${item.medicineName} (${item.dosage}) കഴിച്ചോ? ഇവിടെ തൊടൂ.',
          scheduledDate: scheduledDate,
          notificationDetails: const NotificationDetails(android: androidDetails),
          androidScheduleMode: AndroidScheduleMode.exactAllowWhileIdle,
          payload: payloadJson,
        );
        debugPrint("[MedicationReminder] Snooze notification scheduled for $scheduledDate");
      } catch (e) {
        debugPrint("[MedicationReminder] Snooze notification scheduling error: $e");
      }
    }
  }

  // ---------------------------------------------------------------------------
  // FOREGROUND TICKER & CONCURRENCY GUARD
  // ---------------------------------------------------------------------------

  void _startForegroundEvaluator() {
    _foregroundCheckTimer?.cancel();
    _foregroundCheckTimer = Timer.periodic(const Duration(seconds: 15), (_) {
      _checkForegroundSchedules();
    });
  }

  /// Cancels the foreground schedule evaluation timer
  void stopEvaluator() {
    _foregroundCheckTimer?.cancel();
    _foregroundCheckTimer = null;
  }

  Future<void> _checkForegroundSchedules() async {
    String? elderId;
    if (activeElderIdProvider != null) {
      elderId = activeElderIdProvider!();
    }
    if (elderId == null || elderId.isEmpty) {
      final session = await LocalStorageService.getActiveSession();
      elderId = session?['elder_id'];
    }
    if (elderId == null || elderId.isEmpty) {
      elderId = 'elder_default';
    }

    final now = DateTime.now();
    final currentHour = now.hour;
    final currentMin = now.minute;
    final datePrefix = "${now.year}-${now.month}-${now.day}";

    final meds = await LocalStorageService.getMedications(elderId);
    for (final med in meds) {
      final medId = med['id']?.toString() ?? '';
      final name = med['name']?.toString() ?? 'മരുന്ന്';
      final dosage = med['dosage']?.toString() ?? '';
      final instructions = med['instructions']?.toString();
      final schedules = med['schedules'] as List<dynamic>? ?? [];

      for (final s in schedules) {
        String? timeStr;
        if (s is Map) {
          timeStr = s['time']?.toString() ?? s['time_of_day']?.toString();
        } else if (s is String) {
          timeStr = s;
        }

        if (timeStr == null || timeStr.isEmpty) continue;

        // Check if time matches current minute or recent delay (missed/delayed within 3 min)
        if (_isTimeMatching(timeStr, currentHour, currentMin)) {
          final uniqueDayKey = "$datePrefix-$medId-$timeStr";
          if (!_recentlyTriggeredKeys.contains(uniqueDayKey)) {
            _recentlyTriggeredKeys.add(uniqueDayKey);
            debugPrint("[MedicationReminder] Due reminder detected in foreground: $name ($dosage) at $timeStr");

            // Clean old trigger keys if exceeding 200
            if (_recentlyTriggeredKeys.length > 200) {
              _recentlyTriggeredKeys.clear();
              _recentlyTriggeredKeys.add(uniqueDayKey);
            }

            final item = MedicationReminderItem(
              medicationId: medId,
              medicineName: name,
              dosage: dosage,
              scheduledTime: timeStr,
              instructions: instructions,
            );

            triggerReminder(item);
          }
        }
      }
    }
  }

  /// Matches reminder time with current hour/minute, including handling missed/delayed reminders up to 3 minutes
  static bool _isTimeMatching(String timeStr, int currentHour, int currentMin) {
    final parsed = parseTime(timeStr);
    if (parsed == null) return false;
    final (h, m) = parsed;

    final currentTotalMin = currentHour * 60 + currentMin;
    final scheduledTotalMin = h * 60 + m;

    // Difference in minutes (handling day rollover)
    final diff = (currentTotalMin - scheduledTotalMin + 1440) % 1440;

    // Match if due right now or within the last 3 minutes (grace period for timer jitter/resuming app)
    return diff >= 0 && diff <= 3;
  }

  /// Triggers a medication reminder safely without interrupting active conversation
  void triggerReminder(MedicationReminderItem item) {
    debugPrint("[MedicationReminder] Due reminder triggered: ${item.medicineName} at ${item.scheduledTime}");
    if (isConversationBusy != null && isConversationBusy!()) {
      queuePendingReminder(item);
    } else {
      _dispatchReminder(item);
    }
  }

  /// Queues a pending reminder if the conversation is currently active
  void queuePendingReminder(MedicationReminderItem item) {
    if (!_pendingReminderQueue.any((r) =>
        r.medicationId == item.medicationId &&
        r.scheduledTime == item.scheduledTime)) {
      _pendingReminderQueue.add(item);
      debugPrint("[MedicationReminder] Conversation busy; queued reminder for ${item.medicineName}");
    }
  }

  /// Called when active conversation turns IDLE to drain any pending reminders
  void processNextPendingReminder() {
    if (_pendingReminderQueue.isEmpty) return;
    if (isConversationBusy != null && isConversationBusy!()) return;

    final nextReminder = _pendingReminderQueue.removeAt(0);
    debugPrint("[MedicationReminder] Draining queued reminder: ${nextReminder.medicineName}");
    _dispatchReminder(nextReminder);
  }

  // ---------------------------------------------------------------------------
  // RESPONSE RECORDING & SYNCHRONIZATION
  // ---------------------------------------------------------------------------

  /// Records the elder's response:
  /// - 'taken' (കഴിച്ചു)
  /// - 'snoozed' / 'remind_later' (പിന്നീട്)
  /// - 'skipped' / 'not_taken' (കഴിച്ചില്ല)
  Future<void> recordAdherenceResponse({
    required String elderId,
    required MedicationReminderItem item,
    required String response, // 'taken', 'snoozed', 'skipped'
    String? token,
    String? baseUrl,
    http.Client? httpClient,
  }) async {
    final now = DateTime.now();
    final logId = 'log_${elderId}_${now.millisecondsSinceEpoch}';
    debugPrint("[MedicationReminder] Recording adherence response '$response' for ${item.medicineName} (logId: $logId)");

    // 1. Save to SQLite and queue for idempotent sync
    await LocalStorageService.saveMedicationLog(
      id: logId,
      elderId: elderId,
      medicineId: item.medicationId,
      medicineName: item.medicineName,
      scheduledTime: item.scheduledTime,
      takenStatus: response,
      takenAt: now.toUtc().toIso8601String(),
      notes: "Response: $response (snooze_count: ${item.snoozeCount})",
      timestamp: now,
      syncStatus: 'pending',
    );

    // 2. Action handling
    if (response == 'snoozed') {
      await snoozeReminder(item, minutes: 10);
    } else if (response == 'taken') {
      await cancelReminder(item.medicationId, item.scheduledTime);
    }

    // 3. Try immediate backend sync if token & baseUrl are provided
    if (token != null && token.isNotEmpty && baseUrl != null) {
      try {
        final client = httpClient ?? http.Client();
        final url = Uri.parse('$baseUrl/api/elders/$elderId/medication-logs');
        final res = await client.post(
          url,
          headers: {
            'Content-Type': 'application/json',
            'Authorization': 'Bearer $token',
          },
          body: jsonEncode({
            'id': logId,
            'medicine_id': item.medicationId,
            'medicine_name': item.medicineName,
            'scheduled_time': item.scheduledTime,
            'taken_status': response,
            'taken_at': now.toUtc().toIso8601String(),
            'notes': "Recorded via ElderCare Copilot voice/modal response",
            'timestamp': now.toUtc().toIso8601String(),
          }),
        );
        if (res.statusCode == 200 || res.statusCode == 201) {
          await LocalStorageService.markMedicationLogSynced(logId);
          debugPrint("[MedicationReminder] Adherence log synced with backend successfully: $logId");
        }
      } catch (e) {
        debugPrint("[MedicationReminder] Immediate medication log sync offline fallback: $e");
      }
    }
  }

  void dispose() {
    _foregroundCheckTimer?.cancel();
    _internalSubscription?.cancel();
    _reminderStreamController.close();
  }
}
