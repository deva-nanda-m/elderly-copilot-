import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:http/http.dart' as http;
import 'package:timezone/data/latest_all.dart' as tz;
import 'package:timezone/timezone.dart' as tz;
import 'local_storage_service.dart';

/// Represents a scheduled medication dose prompt (supports single or multiple simultaneous medicines)
class MedicationReminderItem {
  final String reminderId;
  final String userId;
  final String scheduledTime; // e.g. "08:00 AM" or "14:30"
  final String scheduledDatetime;
  final String reminderMessage;
  final String deliveryStatus;
  final String adherenceStatus;
  final int snoozeCount;
  final int? snoozeMinutes;
  final String? snoozeUntil;
  final String? parentReminderId;
  final List<Map<String, dynamic>> medicines;

  // Single-med backwards compatibility fields
  final String _medicationId;
  final String _medicineName;
  final String _dosage;
  final String? _instructions;

  MedicationReminderItem({
    String? reminderId,
    String? userId,
    String? scheduledTime,
    String? scheduledDatetime,
    String? reminderMessage,
    this.deliveryStatus = 'pending',
    this.adherenceStatus = 'not_acknowledged',
    this.snoozeCount = 0,
    this.snoozeMinutes,
    this.snoozeUntil,
    this.parentReminderId,
    List<Map<String, dynamic>>? medicines,
    String medicationId = '',
    String medicineName = 'മരുന്ന്',
    String dosage = '',
    String? instructions,
  }) : reminderId = reminderId ??
            'rem_${userId ?? "elder"}_${DateTime.now().millisecondsSinceEpoch}',
        userId = userId ?? 'elder_default',
        scheduledTime = scheduledTime ?? '',
        scheduledDatetime =
            scheduledDatetime ?? DateTime.now().toUtc().toIso8601String(),
        reminderMessage = reminderMessage ?? '',
        _medicationId = medicationId,
        _medicineName = medicineName,
        _dosage = dosage,
        _instructions = instructions,
        medicines = (medicines != null && medicines.isNotEmpty)
            ? medicines
            : (medicationId.isNotEmpty
                ? [
                    {
                      'medication_id': medicationId,
                      'medicine_name': medicineName,
                      'dosage': dosage,
                      'instructions': instructions,
                    }
                  ]
                : []);

  String get medicationId {
    if (medicines.isNotEmpty) {
      return medicines.first['medication_id']?.toString() ?? _medicationId;
    }
    return _medicationId;
  }

  String get medicineName {
    if (medicines.isNotEmpty) {
      return medicines.first['medicine_name']?.toString() ?? _medicineName;
    }
    return _medicineName;
  }

  String get dosage {
    if (medicines.isNotEmpty) {
      return medicines.first['dosage']?.toString() ?? _dosage;
    }
    return _dosage;
  }

  String? get instructions {
    if (medicines.isNotEmpty) {
      return medicines.first['instructions']?.toString() ?? _instructions;
    }
    return _instructions;
  }

  List<String> get allMedicineNames {
    if (medicines.isNotEmpty) {
      return medicines
          .map((m) => m['medicine_name']?.toString() ?? '')
          .where((s) => s.isNotEmpty)
          .toList();
    }
    return medicineName.isNotEmpty ? [medicineName] : [];
  }

  String get malayalamPrompt {
    if (reminderMessage.trim().isNotEmpty) {
      return reminderMessage;
    }
    if (medicines.length > 1) {
      final medListStr = medicines
          .map((m) => "${m['medicine_name']} (${m['dosage']})")
          .join(', ');
      return "അമ്മേ, ഇപ്പോൾ നിങ്ങളുടെ മരുന്നുകൾ കഴിക്കേണ്ട സമയമായി: $medListStr. മരുന്നുകൾ കഴിച്ചോ?";
    }
    final instrText = (instructions != null && instructions!.trim().isNotEmpty)
        ? " ($instructions)"
        : "";
    return "അമ്മേ, ഇപ്പോൾ നിങ്ങളുടെ $medicineName $dosage$instrText കഴിക്കേണ്ട സമയമായി. മരുന്ന് കഴിച്ചോ?";
  }

  Map<String, dynamic> toMap() {
    return {
      'reminder_id': reminderId,
      'user_id': userId,
      'scheduled_time': scheduledTime,
      'scheduled_datetime': scheduledDatetime,
      'reminder_message':
          reminderMessage.isNotEmpty ? reminderMessage : malayalamPrompt,
      'delivery_status': deliveryStatus,
      'adherence_status': adherenceStatus,
      'snooze_count': snoozeCount,
      'snooze_minutes': snoozeMinutes,
      'snooze_until': snoozeUntil,
      'parent_reminder_id': parentReminderId,
      'medicines': medicines,
      'medication_id': medicationId,
      'medicine_name': medicineName,
      'dosage': dosage,
      'instructions': instructions,
    };
  }

  factory MedicationReminderItem.fromMap(Map<String, dynamic> map) {
    List<Map<String, dynamic>> medsList = [];
    if (map['medicines'] is List) {
      medsList = (map['medicines'] as List)
          .map((e) => Map<String, dynamic>.from(e is Map ? e : {}))
          .toList();
    } else if (map['medicines_json'] is String &&
        (map['medicines_json'] as String).isNotEmpty) {
      try {
        final decoded = jsonDecode(map['medicines_json'] as String);
        if (decoded is List) {
          medsList = decoded
              .map((e) => Map<String, dynamic>.from(e is Map ? e : {}))
              .toList();
        }
      } catch (_) {}
    } else if (map['medication_id'] != null) {
      medsList = [
        {
          'medication_id': map['medication_id']?.toString() ?? '',
          'medicine_name': map['medicine_name']?.toString() ?? 'മരുന്ന്',
          'dosage': map['dosage']?.toString() ?? '',
          'instructions': map['instructions']?.toString(),
        }
      ];
    }

    return MedicationReminderItem(
      reminderId: map['reminder_id']?.toString(),
      userId: map['user_id']?.toString(),
      scheduledTime: map['scheduled_time']?.toString() ?? '',
      scheduledDatetime: map['scheduled_datetime']?.toString(),
      reminderMessage: map['reminder_message']?.toString(),
      deliveryStatus: map['delivery_status']?.toString() ?? 'pending',
      adherenceStatus:
          map['adherence_status']?.toString() ?? 'not_acknowledged',
      snoozeCount: (map['snooze_count'] as num?)?.toInt() ?? 0,
      snoozeMinutes: (map['snooze_minutes'] as num?)?.toInt(),
      snoozeUntil: map['snooze_until']?.toString(),
      parentReminderId: map['parent_reminder_id']?.toString(),
      medicines: medsList,
      medicationId: map['medication_id']?.toString() ?? '',
      medicineName: map['medicine_name']?.toString() ?? 'മരുന്ന്',
      dosage: map['dosage']?.toString() ?? '',
      instructions: map['instructions']?.toString(),
    );
  }
}

/// Comprehensive Medication Reminder Service for ElderCare Copilot.
/// Supports:
/// - Scheduling local notifications via `flutter_local_notifications` and `zonedSchedule`
/// - Foreground proactive triggers synchronized with Malayalam TTS and animations
/// - Non-overlapping concurrency protection during active speech/listening
/// - Background/closed app notification tap handling
/// - Support for multiple simultaneous medications due in the same time slot
/// - Pre-cached and Gemini-phrased Malayalam reminders with deterministic offline fallback
/// - Accessible response logging: Taken (കഴിച്ചു), Remind Later (പിന്നീട്), Not Taken (കഴിച്ചില്ല)
/// - Offline reminders, app restarts, schedule edits, cancellations, and duplicate prevention
class MedicationReminderService {
  MedicationReminderService._internal();
  static final MedicationReminderService instance =
      MedicationReminderService._internal();

  final FlutterLocalNotificationsPlugin _notificationsPlugin =
      FlutterLocalNotificationsPlugin();

  bool _isInitialized = false;
  Timer? _foregroundCheckTimer;

  // Single broadcast stream controller for reminders
  final StreamController<MedicationReminderItem> _reminderStreamController =
      StreamController<MedicationReminderItem>.broadcast();
  Stream<MedicationReminderItem> get reminderStream =>
      _reminderStreamController.stream;

  // Active reminder queue if user is currently speaking/listening
  final List<MedicationReminderItem> _pendingReminderQueue = [];
  List<MedicationReminderItem> get pendingReminders =>
      List.unmodifiable(_pendingReminderQueue);

  // Callback to check if host UI conversation is currently busy
  bool Function()? isConversationBusy;

  // Callback to provide active elderId
  String Function()? activeElderIdProvider;

  // Callback for foreground reminder triggers
  void Function(MedicationReminderItem)? onForegroundReminderTriggered;

  /// Configurable default snooze duration in minutes when elder does not specify one
  static int defaultSnoozeMinutes = 10;

  // Track fired reminders in current day to avoid double-firing
  final Set<String> _recentlyTriggeredKeys = {};

  // Active snooze timers keyed by root/parent reminderId to prevent duplicate snooze schedules
  final Map<String, Timer> _activeSnoozeTimers = {};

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
        debugPrint(
            "[MedicationReminder] Local timezone set to: ${localLoc.name} (${now.timeZoneOffset})");
      }
    } catch (e) {
      debugPrint("[MedicationReminder] ensureTimezoneInitialized error: $e");
    }
  }

  /// Calculates the next occurrence of a daily scheduled time as a TZDateTime
  static tz.TZDateTime calculateNextOccurrence(String timeStr,
      {DateTime? from}) {
    ensureTimezoneInitialized();
    final parsed = parseTime(timeStr);
    final base = from != null
        ? tz.TZDateTime.from(from, tz.local)
        : tz.TZDateTime.now(tz.local);
    if (parsed == null) {
      debugPrint(
          "[MedicationReminder] Unparseable time string '$timeStr', defaulting to +1 min");
      return base.add(const Duration(minutes: 1));
    }
    final (hour, minute) = parsed;
    var scheduled =
        tz.TZDateTime(tz.local, base.year, base.month, base.day, hour, minute);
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

    // 1. Initialize timezone database
    ensureTimezoneInitialized();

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
            debugPrint(
                "[MedicationReminder] onDidReceiveNotificationResponse payload: $payload");
            _handleNotificationPayload(payload);
          }
        },
      );

      // Create Android Notification Channel with Importance.max for heads-up alerts
      if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
        final androidImpl = _notificationsPlugin
            .resolvePlatformSpecificImplementation<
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
          debugPrint(
              "[MedicationReminder] Android notification channel created: ${channel.id}");
        }
      }
    } catch (e) {
      debugPrint(
          "[MedicationReminder] MedicationReminderService plugin init exception: $e");
    }

    _isInitialized = true;

    // Start background/foreground periodic schedule evaluator (every 15 seconds)
    _startForegroundEvaluator();

    // Check if app was launched via tapping a notification while terminated
    try {
      final launchDetails =
          await _notificationsPlugin.getNotificationAppLaunchDetails();
      if (launchDetails != null && launchDetails.didNotificationLaunchApp) {
        final payload = launchDetails.notificationResponse?.payload;
        if (payload != null && payload.isNotEmpty) {
          debugPrint(
              "[MedicationReminder] App launched from notification: $payload");
          Future.delayed(const Duration(milliseconds: 1200), () {
            _handleNotificationPayload(payload);
          });
        }
      }
    } catch (e) {
      debugPrint(
          "[MedicationReminder] Error checking notification launch details: $e");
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
          final notifGranted =
              await androidImpl.requestNotificationsPermission();
          final alarmGranted = await androidImpl.requestExactAlarmsPermission();
          debugPrint(
              "[MedicationReminder] Android permissions - notifications: $notifGranted, exact alarms: $alarmGranted");
          return notifGranted ?? true;
        }
      } else if (!kIsWeb &&
          (defaultTargetPlatform == TargetPlatform.iOS ||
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
      debugPrint(
          "[MedicationReminder] Notification tapped payload received for ${item.medicineName}");

      // Mark delivered in local storage
      LocalStorageService.updateReminderDeliveryStatus(
        item.reminderId,
        'delivered',
        deliveredAt: DateTime.now(),
      );

      // If active conversation is running, queue it gracefully
      if (isConversationBusy != null && isConversationBusy!()) {
        queuePendingReminder(item);
      } else {
        _dispatchReminder(item);
      }
    } catch (e) {
      debugPrint(
          "[MedicationReminder] Failed to parse notification payload: $e");
    }
  }

  // ---------------------------------------------------------------------------
  // DETERMINISTIC NOTIFICATION ID GENERATOR (PREVENTS DUPLICATES)
  // ---------------------------------------------------------------------------

  static int generateNotificationId(String key, String timeStr) {
    final combined = '$key::$timeStr';
    return (combined.hashCode & 0x7FFFFFFF) % 1000000;
  }

  // ---------------------------------------------------------------------------
  // MALAYALAM CONVERSATIONAL REMINDER GENERATION (GEMINI + OFFLINE FALLBACK)
  // ---------------------------------------------------------------------------

  /// Generates or retrieves natural Malayalam reminder phrasing via Gemini, with offline fallback template
  static Future<String> generateReminderMessage({
    required String userId,
    required List<Map<String, dynamic>> medicines,
    required String scheduledTime,
    String? baseUrl,
    String? token,
    http.Client? httpClient,
  }) async {
    // 1. If online and backend is reachable, try calling POST /api/medications/generate-message
    if (baseUrl != null && baseUrl.isNotEmpty) {
      final client = httpClient ?? http.Client();
      try {
        final url = Uri.parse('$baseUrl/api/medications/generate-message');
        final res = await client.post(
          url,
          headers: {
            'Content-Type': 'application/json',
            if (token != null && token.isNotEmpty)
              'Authorization': 'Bearer $token',
          },
          body: jsonEncode({
            'user_id': userId,
            'medicines': medicines.map((m) => {
                  'medicine_id': m['medication_id'] ?? m['id'] ?? '',
                  'name': m['medicine_name'] ?? m['name'] ?? '',
                  'dosage': m['dosage'] ?? '',
                  'instructions': m['instructions'],
                }).toList(),
            'scheduled_time': scheduledTime,
          }),
        ).timeout(const Duration(seconds: 4));

        if (res.statusCode == 200) {
          final data = jsonDecode(utf8.decode(res.bodyBytes));
          final msg = data['reminder_message']?.toString();
          if (msg != null && msg.trim().isNotEmpty) {
            return msg.trim();
          }
        }
      } catch (e) {
        debugPrint(
            "[MedicationReminder] generateReminderMessage API fallback: $e");
      } finally {
        if (httpClient == null) client.close();
      }
    }

    // 2. Deterministic offline Malayalam template fallback
    if (medicines.length > 1) {
      final medListStr = medicines
          .map((m) => "${m['medicine_name'] ?? m['name']} (${m['dosage']})")
          .join(', ');
      return "അമ്മേ, ഇപ്പോൾ നിങ്ങളുടെ മരുന്നുകൾ കഴിക്കേണ്ട സമയമായി: $medListStr. മരുന്നുകൾ കഴിച്ചോ?";
    }
    final first = medicines.isNotEmpty ? medicines.first : <String, dynamic>{};
    final name = first['medicine_name'] ?? first['name'] ?? 'മരുന്ന്';
    final dose = first['dosage'] ?? '';
    return "അമ്മേ, ഇപ്പോൾ നിങ്ങളുടെ $name $dose കഴിക്കേണ്ട സമയമായി. മരുന്ന് കഴിച്ചോ?";
  }

  // ---------------------------------------------------------------------------
  // REMINDER SCHEDULING (ANDROID NOTIFICATIONS & FOREGROUND EVALUATION)
  // ---------------------------------------------------------------------------

  /// Reschedules all active medication reminders for the elder (e.g., on app start/restart)
  /// Groups multiple medicines due at the same time slot into a single coordinated alert
  Future<void> rescheduleAllActiveReminders(
    String elderId, {
    String? baseUrl,
    String? token,
  }) async {
    final meds = await LocalStorageService.getMedications(elderId);
    final now = DateTime.now();
    debugPrint(
        "[MedicationReminder] Rescheduling all active reminders for elder: $elderId (${meds.length} medications)");

    // Group active schedules by time slot string (e.g. "08:00 AM")
    final Map<String, List<Map<String, dynamic>>> slotGroups = {};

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
          slotGroups.putIfAbsent(timeStr, () => []).add({
            'medication_id': medId,
            'medicine_name': name,
            'dosage': dosage,
            'instructions': instructions,
          });
        }
      }
    }

    for (final entry in slotGroups.entries) {
      final timeStr = entry.key;
      final medList = entry.value;

      final message = await generateReminderMessage(
        userId: elderId,
        medicines: medList,
        scheduledTime: timeStr,
        baseUrl: baseUrl,
        token: token,
      );

      final reminder = MedicationReminderItem(
        reminderId:
            'rem_${elderId}_${timeStr.replaceAll(' ', '_')}_${now.millisecondsSinceEpoch}',
        userId: elderId,
        scheduledTime: timeStr,
        reminderMessage: message,
        medicines: medList,
      );

      await scheduleLocalNotification(reminder);
    }

    // Restore any persisted snoozed reminders across app restarts
    await restoreSnoozedReminders(elderId);

    debugPrint(
        "[MedicationReminder] Rescheduled ${slotGroups.length} reminder time slots for elder $elderId");
  }

  /// Schedules a system tray local notification for a medication reminder using zonedSchedule
  Future<void> scheduleLocalNotification(MedicationReminderItem item) async {
    if (kIsWeb) {
      debugPrint(
          "[MedicationReminder] Web platform: skipping native OS notification for ${item.medicineName}");
      return;
    }

    final notifId =
        generateNotificationId(item.reminderId, item.scheduledTime);
    final payloadJson = jsonEncode(item.toMap());

    final medSummary = item.medicines.length > 1
        ? item.medicines
            .map((m) => "${m['medicine_name']} (${m['dosage']})")
            .join(', ')
        : "${item.medicineName} (${item.dosage})";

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
      debugPrint(
          "[MedicationReminder] Scheduling local notification (ID: $notifId) for $medSummary at $scheduledDate");

      await _notificationsPlugin.zonedSchedule(
        id: notifId,
        title: '💊 മരുന്ന് കഴിക്കാനുള്ള സമയമായി!',
        body: '$medSummary കഴിക്കാൻ സമയമായി. ഇവിടെ തൊടൂ.',
        scheduledDate: scheduledDate,
        notificationDetails: notificationDetails,
        androidScheduleMode: AndroidScheduleMode.exactAllowWhileIdle,
        matchDateTimeComponents: DateTimeComponents.time,
        payload: payloadJson,
      );
      debugPrint(
          "[MedicationReminder] Notification scheduled successfully for $medSummary at $scheduledDate");
    } catch (e) {
      debugPrint("[MedicationReminder] Local notification scheduling error: $e");
    }
  }

  /// Cancels scheduled local notification for a specific medication slot
  Future<void> cancelReminder(String reminderIdOrMedId, String timeStr) async {
    final notifId = generateNotificationId(reminderIdOrMedId, timeStr);
    try {
      await _notificationsPlugin.cancel(id: notifId);
      debugPrint(
          "[MedicationReminder] Cancelled notification ID: $notifId for slot: $timeStr");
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
      debugPrint(
          "[MedicationReminder] Cancelled all notifications for med: $medicationId");
    } catch (e) {
      debugPrint("[MedicationReminder] Cancel all notifications error: $e");
    }
  }

  // ---------------------------------------------------------------------------
  // SNOOZE / REMIND LATER (REPEATED REMINDERS)
  // ---------------------------------------------------------------------------

  /// Schedules a snooze reminder (defaults to [defaultSnoozeMinutes] when unspecified),
  /// persists it in SQLite so it survives app restarts, and prevents duplicates.
  Future<MedicationReminderItem> snoozeReminder(
    MedicationReminderItem item, {
    int? minutes,
  }) async {
    final effectiveMinutes =
        (minutes != null && minutes > 0) ? minutes : defaultSnoozeMinutes;
    final fireAt = DateTime.now().add(Duration(minutes: effectiveMinutes));
    final snoozedTimeStr =
        "${fireAt.hour.toString().padLeft(2, '0')}:${fireAt.minute.toString().padLeft(2, '0')}";
    final rootId = item.parentReminderId ?? item.reminderId;
    final nextSnoozeCount = item.snoozeCount + 1;
    final snoozedItem = MedicationReminderItem(
      reminderId: '${rootId}_snooze_$nextSnoozeCount',
      userId: item.userId,
      scheduledTime: snoozedTimeStr,
      scheduledDatetime: fireAt.toUtc().toIso8601String(),
      reminderMessage: item.reminderMessage,
      medicines: item.medicines,
      medicationId: item.medicationId,
      medicineName: item.medicineName,
      dosage: item.dosage,
      instructions: item.instructions,
      snoozeCount: nextSnoozeCount,
      snoozeMinutes: effectiveMinutes,
      snoozeUntil: fireAt.toUtc().toIso8601String(),
      parentReminderId: rootId,
    );

    debugPrint(
        "[MedicationReminder] Snoozing reminder for ${item.medicineName} by $effectiveMinutes min (new time: $snoozedTimeStr)");

    // Cancel any existing snooze timer & child records for this root reminder to prevent duplicates
    _activeSnoozeTimers[rootId]?.cancel();
    await LocalStorageService.cancelPendingSnoozesForParent(rootId);

    // Persist snoozed reminder in SQLite so it survives app restarts
    await LocalStorageService.saveReminderHistoryItem(
      reminderId: snoozedItem.reminderId,
      userId: snoozedItem.userId,
      medicationId: snoozedItem.medicines
          .map((m) => m['medication_id']?.toString() ?? '')
          .where((s) => s.isNotEmpty)
          .join(', '),
      medicineName: snoozedItem.medicines.isNotEmpty
          ? snoozedItem.medicines.map((m) => m['medicine_name']).join(', ')
          : snoozedItem.medicineName,
      dosage: snoozedItem.medicines.isNotEmpty
          ? snoozedItem.medicines.map((m) => m['dosage']).join(', ')
          : snoozedItem.dosage,
      scheduledDatetime: snoozedItem.scheduledDatetime,
      reminderMessage: snoozedItem.malayalamPrompt,
      deliveryStatus: 'pending',
      adherenceStatus: 'not_acknowledged',
      scheduledTime: snoozedTimeStr,
      snoozeCount: nextSnoozeCount,
      snoozeMinutes: effectiveMinutes,
      snoozeUntil: snoozedItem.snoozeUntil,
      parentReminderId: rootId,
      medicinesJson: jsonEncode(snoozedItem.medicines),
    );

    // 1. One-shot delayed timer for foreground app
    _activeSnoozeTimers[rootId] = Timer(Duration(minutes: effectiveMinutes), () async {
      _activeSnoozeTimers.remove(rootId);
      await LocalStorageService.updateReminderDeliveryStatus(
        snoozedItem.reminderId,
        'delivered',
        deliveredAt: DateTime.now(),
      );
      triggerReminder(snoozedItem);
    });

    // 2. Scheduled local notification for background app (deterministic ID per rootId)
    if (!kIsWeb) {
      final snoozeNotifId = generateNotificationId(rootId, 'snooze');
      final payloadJson = jsonEncode(snoozedItem.toMap());
      final scheduledDate =
          tz.TZDateTime.now(tz.local).add(Duration(minutes: effectiveMinutes));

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
          body: 'അമ്മേ, ${item.medicineName} (${item.dosage}) കഴിച്ചോ? ഇവിടെ തൊടൂ.',
          scheduledDate: scheduledDate,
          notificationDetails:
              const NotificationDetails(android: androidDetails),
          androidScheduleMode: AndroidScheduleMode.exactAllowWhileIdle,
          payload: payloadJson,
        );
        debugPrint(
            "[MedicationReminder] Snooze notification scheduled for $scheduledDate");
      } catch (e) {
        debugPrint(
            "[MedicationReminder] Snooze notification scheduling error: $e");
      }
    }

    return snoozedItem;
  }

  /// Restores persisted pending snoozed reminders after an app restart
  Future<void> restoreSnoozedReminders(String elderId) async {
    final pendingSnoozes =
        await LocalStorageService.getActiveSnoozedReminders(elderId);
    if (pendingSnoozes.isEmpty) return;

    final nowUtc = DateTime.now().toUtc();
    for (final row in pendingSnoozes) {
      final snoozeUntilStr = row['snooze_until']?.toString();
      final fireUtc =
          snoozeUntilStr != null ? DateTime.tryParse(snoozeUntilStr)?.toUtc() : null;
      if (fireUtc == null) continue;

      final item = MedicationReminderItem.fromMap(row);
      final rootId = item.parentReminderId ?? item.reminderId;
      if (_activeSnoozeTimers.containsKey(rootId)) continue;

      final remaining = fireUtc.difference(nowUtc);
      if (remaining.inSeconds <= 0) {
        // Snooze deadline elapsed while app was closed; deliver if within 4 hours
        if (remaining.inHours.abs() <= 4) {
          await LocalStorageService.updateReminderDeliveryStatus(
            item.reminderId,
            'delivered',
            deliveredAt: DateTime.now(),
          );
          triggerReminder(item);
        } else {
          await LocalStorageService.cancelPendingSnoozesForParent(rootId);
        }
      } else {
        _activeSnoozeTimers[rootId] = Timer(remaining, () async {
          _activeSnoozeTimers.remove(rootId);
          await LocalStorageService.updateReminderDeliveryStatus(
            item.reminderId,
            'delivered',
            deliveredAt: DateTime.now(),
          );
          triggerReminder(item);
        });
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

    // Group due medicines by time slot
    final Map<String, List<Map<String, dynamic>>> dueByTime = {};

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
          dueByTime.putIfAbsent(timeStr, () => []).add({
            'medication_id': medId,
            'medicine_name': name,
            'dosage': dosage,
            'instructions': instructions,
          });
        }
      }
    }

    // Trigger grouped reminders for each due time slot
    for (final entry in dueByTime.entries) {
      final timeStr = entry.key;
      final medList = entry.value;
      final uniqueDayKey = "$datePrefix-$elderId-$timeStr";

      if (!_recentlyTriggeredKeys.contains(uniqueDayKey)) {
        _recentlyTriggeredKeys.add(uniqueDayKey);
        debugPrint(
            "[MedicationReminder] Due reminder detected in foreground for $timeStr (${medList.length} medicines)");

        // Clean old trigger keys if exceeding 200
        if (_recentlyTriggeredKeys.length > 200) {
          _recentlyTriggeredKeys.clear();
          _recentlyTriggeredKeys.add(uniqueDayKey);
        }

        final reminderId =
            'rem_${elderId}_${now.year}${now.month.toString().padLeft(2, '0')}${now.day.toString().padLeft(2, '0')}_${timeStr.replaceAll(' ', '_')}';

        // Skip if this dose was already delivered or acknowledged in SQLite (survives restarts)
        final existing = await LocalStorageService.getReminderHistoryItem(reminderId);
        if (existing != null &&
            (existing['delivery_status'] == 'delivered' ||
                existing['adherence_status'] != 'not_acknowledged')) {
          continue;
        }

        final message = await generateReminderMessage(
          userId: elderId,
          medicines: medList,
          scheduledTime: timeStr,
        );

        final item = MedicationReminderItem(
          reminderId: reminderId,
          userId: elderId,
          scheduledTime: timeStr,
          scheduledDatetime: now.toUtc().toIso8601String(),
          reminderMessage: message,
          deliveryStatus: 'delivered',
          medicines: medList,
        );

        // Record delivery in local SQLite reminder history
        await LocalStorageService.saveReminderHistoryItem(
          reminderId: item.reminderId,
          userId: item.userId,
          medicationId: item.medicationId,
          medicineName:
              item.medicines.map((m) => m['medicine_name']).join(', '),
          dosage: item.medicines.map((m) => m['dosage']).join(', '),
          scheduledDatetime: item.scheduledDatetime,
          notificationDeliveredAt: now.toUtc().toIso8601String(),
          reminderMessage: item.malayalamPrompt,
          deliveryStatus: 'delivered',
          adherenceStatus: 'not_acknowledged',
          scheduledTime: item.scheduledTime,
          medicinesJson: jsonEncode(item.medicines),
        );

        triggerReminder(item);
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
    debugPrint(
        "[MedicationReminder] Due reminder triggered: ${item.medicineName} at ${item.scheduledTime}");
    if (isConversationBusy != null && isConversationBusy!()) {
      queuePendingReminder(item);
    } else {
      _dispatchReminder(item);
    }
  }

  /// Queues a pending reminder if the conversation is currently active
  void queuePendingReminder(MedicationReminderItem item) {
    if (!_pendingReminderQueue.any((r) =>
        r.reminderId == item.reminderId ||
        (r.medicationId == item.medicationId &&
            r.scheduledTime == item.scheduledTime))) {
      _pendingReminderQueue.add(item);
      debugPrint(
          "[MedicationReminder] Conversation busy; queued reminder for ${item.medicineName}");
    }
  }

  /// Called when active conversation turns IDLE to drain any pending reminders
  void processNextPendingReminder() {
    if (_pendingReminderQueue.isEmpty) return;
    if (isConversationBusy != null && isConversationBusy!()) return;

    final nextReminder = _pendingReminderQueue.removeAt(0);
    debugPrint(
        "[MedicationReminder] Draining queued reminder: ${nextReminder.medicineName}");
    _dispatchReminder(nextReminder);
  }

  // ---------------------------------------------------------------------------
  // RESPONSE RECORDING & SYNCHRONIZATION
  // ---------------------------------------------------------------------------

  /// Cancels all active snooze timers (for tests or dispose)
  void clearActiveSnoozeTimers() {
    for (final t in _activeSnoozeTimers.values) {
      t.cancel();
    }
    _activeSnoozeTimers.clear();
  }

  /// Records the elder's response:
  /// - 'taken' (കഴിച്ചു)
  /// - 'remind_later' / 'snoozed' (പിന്നീട്)
  /// - 'not_taken' / 'skipped' (കഴിച്ചില്ല)
  Future<void> recordAdherenceResponse({
    required String elderId,
    required MedicationReminderItem item,
    required String response, // 'taken', 'remind_later', 'snoozed', 'not_taken', 'skipped'
    int? snoozeMinutes,
    String? token,
    String? baseUrl,
    http.Client? httpClient,
  }) async {
    final now = DateTime.now();
    final isPostpone = (response == 'snoozed' ||
        response == 'remind_later' ||
        response == 'postponed');
    final isTaken = (response == 'taken');
    final adherenceStatus =
        isTaken ? 'taken' : (isPostpone ? 'postponed' : 'not_taken');
    final logTakenStatus =
        isTaken ? 'taken' : (isPostpone ? 'remind_later' : 'not_taken');

    // Duplicate acknowledgement guard: do not create duplicate logs if already acknowledged with same terminal status
    final existingHistory =
        await LocalStorageService.getReminderHistoryItem(item.reminderId);
    if (existingHistory != null) {
      final prevStatus = existingHistory['adherence_status']?.toString();
      if ((prevStatus == 'taken' || prevStatus == 'not_taken') &&
          prevStatus == adherenceStatus) {
        debugPrint(
            "[MedicationReminder] Duplicate adherence response ignored for ${item.reminderId} ($adherenceStatus)");
        return;
      }
    } else {
      // Ensure reminder history record exists locally before acknowledging (e.g. direct test or notification)
      await LocalStorageService.saveReminderHistoryItem(
        reminderId: item.reminderId,
        userId: elderId,
        medicationId: item.medicationId,
        medicineName: item.medicines.isNotEmpty
            ? item.medicines.map((m) => m['medicine_name']).join(', ')
            : item.medicineName,
        dosage: item.medicines.isNotEmpty
            ? item.medicines.map((m) => m['dosage']).join(', ')
            : item.dosage,
        scheduledDatetime: item.scheduledDatetime,
        notificationDeliveredAt: now.toUtc().toIso8601String(),
        reminderMessage: item.malayalamPrompt,
        deliveryStatus: 'delivered',
        adherenceStatus: 'not_acknowledged',
        scheduledTime: item.scheduledTime,
        snoozeCount: item.snoozeCount,
        parentReminderId: item.parentReminderId,
        medicinesJson: jsonEncode(item.medicines),
      );
    }

    final effectiveSnoozeMinutes =
        isPostpone ? (snoozeMinutes ?? defaultSnoozeMinutes) : null;
    final snoozeUntilIso = isPostpone
        ? now.add(Duration(minutes: effectiveSnoozeMinutes!)).toUtc().toIso8601String()
        : null;

    debugPrint(
        "[MedicationReminder] Recording adherence response '$logTakenStatus' ($adherenceStatus) for ${item.medicineName} (reminderId: ${item.reminderId})");

    // 1. Acknowledge in local SQLite reminder history table
    await LocalStorageService.acknowledgeReminderHistoryItem(
      item.reminderId,
      adherenceStatus,
      acknowledgedAt: now,
      notes: "Response: $logTakenStatus (snooze_count: ${item.snoozeCount})",
      snoozeMinutes: effectiveSnoozeMinutes,
      snoozeUntil: snoozeUntilIso,
    );

    // 2. Save deterministic log per (reminderId, medicineId) so duplicates never create extra rows
    final medsToLog = item.medicines.isNotEmpty
        ? item.medicines
        : [
            {
              'medication_id': item.medicationId,
              'medicine_name': item.medicineName,
            }
          ];
    for (int i = 0; i < medsToLog.length; i++) {
      final med = medsToLog[i];
      final medId = med['medication_id']?.toString() ?? item.medicationId;
      final medName = med['medicine_name']?.toString() ?? item.medicineName;
      final safeMedKey = medId.isNotEmpty ? medId : 'med_$i';
      final logId = 'log_${item.reminderId}_$safeMedKey';

      await LocalStorageService.saveMedicationLog(
        id: logId,
        elderId: elderId,
        medicineId: medId,
        medicineName: medName,
        scheduledTime: item.scheduledTime,
        takenStatus: logTakenStatus,
        takenAt: isTaken ? now.toUtc().toIso8601String() : null,
        notes: "Reminder ID: ${item.reminderId}, Adherence: $adherenceStatus",
        timestamp: now,
        syncStatus: 'pending',
      );
    }

    // 3. Action handling
    final rootId = item.parentReminderId ?? item.reminderId;
    if (isPostpone) {
      await snoozeReminder(item, minutes: effectiveSnoozeMinutes);
    } else if (isTaken) {
      _activeSnoozeTimers[rootId]?.cancel();
      _activeSnoozeTimers.remove(rootId);
      await LocalStorageService.cancelPendingSnoozesForParent(rootId);
      await cancelReminder(item.reminderId, item.scheduledTime);
      await cancelReminder(rootId, 'snooze');
    } else {
      // not_taken: cancel pending snoozes for this reminder without recommending extra dose
      _activeSnoozeTimers[rootId]?.cancel();
      _activeSnoozeTimers.remove(rootId);
      await LocalStorageService.cancelPendingSnoozesForParent(rootId);
    }

    // 4. Try immediate backend sync if token & baseUrl are provided
    if (token != null && token.isNotEmpty && baseUrl != null) {
      final client = httpClient ?? http.Client();
      try {
        final ackUrl = Uri.parse(
            '$baseUrl/api/medications/reminders/${item.reminderId}/acknowledge');
        final ackRes = await client.post(
          ackUrl,
          headers: {
            'Content-Type': 'application/json',
            'Authorization': 'Bearer $token',
          },
          body: jsonEncode({
            'user_id': elderId,
            'adherence_status': adherenceStatus,
            'acknowledged_at': now.toUtc().toIso8601String(),
            'snooze_minutes': ?effectiveSnoozeMinutes,
            'notes': "Recorded via ElderCare Copilot",
          }),
        );
        if (ackRes.statusCode == 200) {
          await LocalStorageService.markReminderHistorySynced(item.reminderId);
          for (int i = 0; i < medsToLog.length; i++) {
            final medId = medsToLog[i]['medication_id']?.toString() ?? item.medicationId;
            final safeMedKey = medId.isNotEmpty ? medId : 'med_$i';
            await LocalStorageService.markMedicationLogSynced('log_${item.reminderId}_$safeMedKey');
          }
          debugPrint(
              "[MedicationReminder] Reminder acknowledgement synced with backend: ${item.reminderId}");
        }
      } catch (e) {
        debugPrint(
            "[MedicationReminder] Immediate medication log sync offline fallback: $e");
      } finally {
        if (httpClient == null) client.close();
      }
    }
  }

  void dispose() {
    _foregroundCheckTimer?.cancel();
    clearActiveSnoozeTimers();
    _reminderStreamController.close();
  }
}
