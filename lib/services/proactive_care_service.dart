import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'local_storage_service.dart';
import 'medication_reminder_service.dart';

/// Proactive Care Engine Coordination Service
///
/// Responsibilities:
/// - Enforces strict priority: Medication Reminders > Health Check-ins
/// - Prevents health check-ins during or immediately after medication reminders
/// - Avoids asking repetitive medication questions
/// - Parses natural Malayalam voice responses ("കഴിച്ചു", "കഴിച്ചില്ല", "പിന്നീട്")
/// - Manages active reminder state and coordinates with Flutter TTS & dialogs
class ProactiveCareService {
  ProactiveCareService._internal();
  static final ProactiveCareService instance = ProactiveCareService._internal();

  // Active reminder context
  MedicationReminderItem? _activeReminder;
  MedicationReminderItem? get activeReminder => _activeReminder;

  bool _isMedicationReminderDelivering = false;
  bool get isMedicationReminderDelivering => _isMedicationReminderDelivering;

  DateTime? _lastReminderDeliveredTime;
  static const Duration _reminderCooldown = Duration(minutes: 5);
  Timer? _proactivePollTimer;
  Timer? _proactiveInitialTimer;
  final Set<String> _deliveredCheckinIds = {};

  /// Sets the currently active medication reminder instance
  void setActiveReminder(MedicationReminderItem? reminder) {
    _activeReminder = reminder;
    if (reminder != null) {
      _isMedicationReminderDelivering = true;
      _lastReminderDeliveredTime = DateTime.now();
    }
  }

  /// Marks the delivery/dialog as completed (though user may still respond via voice in chat)
  void markReminderDelivered(String reminderId) {
    _isMedicationReminderDelivering = false;
    _lastReminderDeliveredTime = DateTime.now();
  }

  /// Clears active reminder once acknowledged
  void clearActiveReminder() {
    _activeReminder = null;
    _isMedicationReminderDelivering = false;
  }

  // ---------------------------------------------------------------------------
  // PRIORITY & SAFETY GUARDS
  // ---------------------------------------------------------------------------

  /// Checks whether an ordinary proactive health check-in (hydration, mobility, mood)
  /// is permitted. Strictly returns false if a medication reminder is due, delivering,
  /// or delivered within cooldown period.
  Future<bool> canInitiateHealthCheckin(String elderId) async {
    // 1. Never interrupt if a medication reminder is currently delivering
    if (_isMedicationReminderDelivering) {
      debugPrint("[ProactiveCare] Health check-in suppressed: Medication reminder actively delivering");
      return false;
    }

    // 2. Cooldown guard: do not distract elder right after medication reminder
    if (_lastReminderDeliveredTime != null) {
      final elapsed = DateTime.now().difference(_lastReminderDeliveredTime!);
      if (elapsed < _reminderCooldown) {
        debugPrint("[ProactiveCare] Health check-in suppressed: Within post-medication cooldown (${elapsed.inMinutes}m)");
        return false;
      }
    }

    // 3. Priority guard: check if any medication is currently due right now
    final now = DateTime.now();
    final meds = await LocalStorageService.getMedications(elderId);
    for (final med in meds) {
      final schedules = med['schedules'] as List<dynamic>? ?? [];
      for (final s in schedules) {
        String? timeStr;
        if (s is Map) {
          timeStr = s['time']?.toString() ?? s['time_of_day']?.toString();
        } else if (s is String) {
          timeStr = s;
        }
        if (timeStr == null || timeStr.isEmpty) continue;

        final parsed = MedicationReminderService.parseTime(timeStr);
        if (parsed != null) {
          final (h, m) = parsed;
          final currentMin = now.hour * 60 + now.minute;
          final schedMin = h * 60 + m;
          final diff = (currentMin - schedMin + 1440) % 1440;
          if (diff >= 0 && diff <= 5) {
            debugPrint("[ProactiveCare] Health check-in suppressed: Medication ${med['name']} is due at $timeStr");
            return false;
          }
        }
      }
    }

    return true;
  }

  // ---------------------------------------------------------------------------
  // MALAYALAM VOICE ACKNOWLEDGEMENT PARSER
  // ---------------------------------------------------------------------------

  /// Parses conversational Malayalam speech to extract medication adherence intent.
  /// Returns: 'taken', 'not_taken', 'snoozed', or null if unclear/unrelated.
  static String? detectAdherenceIntent(String userSpeech) {
    final lower = userSpeech.trim().toLowerCase();
    if (lower.isEmpty) return null;

    // 1. NOT TAKEN (checked first so negative phrases like "ഇല്ല കഴിച്ചിട്ടില്ല" are never misread as taken)
    final notTakenPatterns = [
      RegExp(r'ഇതുവരെ\s*കഴിച്ചിട്ടില്ല'),
      RegExp(r'ഇതുവരെ\s*കഴിച്ചില്ല'),
      RegExp(r'കഴിച്ചിട്ടില്ല'),
      RegExp(r'കഴിച്ചില്ല'),
      RegExp(r'കഴിക്കാൻ\s*പറ്റിയില്ല'),
      RegExp(r'കഴിക്കാൻ\s*കഴിഞ്ഞില്ല'),
      RegExp(r'കഴിക്കാൻ\s*സാധിച്ചില്ല'),
      RegExp(r'എടുത്തിട്ടില്ല'),
      RegExp(r'എടുത്തില്ല'),
      RegExp(r'മറന്നു'),
      RegExp(r'കഴിക്കില്ല'),
      RegExp(r'^\s*(?:ഇല്ല|വേണ്ട|പറ്റിയില്ല|no|nope)\s*[.!]?\s*$'),
      RegExp(r'(?:ഇല്ല|no)\s*,?\s*(?:ഞാൻ\s*)?(?:കഴിച്ച|എടുത്ത|took|taken)'),
      RegExp(r"\b(?:did not take|didn't take|not taken|haven't taken|have not taken|not yet)\b"),
    ];
    for (final p in notTakenPatterns) {
      if (p.hasMatch(lower)) {
        return 'not_taken';
      }
    }

    // 2. SNOOZE / REMIND LATER (പിന്നീട് ഓർമ്മിപ്പിക്കണം / കുറച്ചു കഴിഞ്ഞ് / 15 മിനിറ്റ് കഴിഞ്ഞ്)
    final snoozePatterns = [
      RegExp(r'പിന്നീട്\s*ഓർമ്മിപ്പിക്ക'),
      RegExp(r'പിന്നെ\s*ഓർമ്മിപ്പിക്ക'),
      RegExp(r'കുറച്ച[ു്]\s*കഴിഞ്ഞ്'),
      RegExp(r'അല[്‍]?പം\s*കഴിഞ്ഞ്'),
      RegExp(r'(?:മിനിറ്റ്|മിനിട്ട്|മിനുട്ട്|മണിക്കൂർ)\s*കഴിഞ്ഞ്'),
      RegExp(r'അര\s*മണിക്കൂർ\s*കഴിഞ്ഞ്'),
      RegExp(r'ഓർമ്മിപ്പിക്കണം'),
      RegExp(r'ഓർമ്മിപ്പിക്കൂ'),
      RegExp(r'പിന്നീട്\s*കഴിക്കാം'),
      RegExp(r'പിന്നെ\s*കഴിക്കാം'),
      RegExp(r'ഇപ്പൊ\s*വേണ്ട|ഇപ്പോൾ\s*വേണ്ട'),
      RegExp(r'പിന്നീട്|പിന്നെ|ശേഷം'),
      RegExp(r'\b(?:remind\s*(?:me\s*)?later|take\s*later|will\s*take\s*later|snooze|postpone)\b'),
      RegExp(r'\b(?:in|after)\s+\d+\s*(?:min|mins|minute|minutes|hr|hrs|hour|hours)\b'),
    ];
    for (final p in snoozePatterns) {
      if (p.hasMatch(lower)) {
        return 'snoozed';
      }
    }

    // 3. TAKEN (കഴിച്ചു / കഴിച്ചുകഴിഞ്ഞു / കഴിച്ചിട്ടുണ്ട് / എടുത്തു / അതെ)
    final negativeOrQuestionGuard = RegExp(
      r'കഴിച്ചില്ല|കഴിച്ചിട്ടില്ല|ഇല്ല|വേണ്ട|മറന്നു|എടുത്തില്ല|എടുത്തിട്ടില്ല|പറ്റിയില്ല|കഴിഞ്ഞില്ല|പിന്നീട്|പിന്നെ|ഓർമ്മിപ്പിക്ക|കഴിക്കാം|കഴിച്ചോ|\b(?:not|didn.?t|haven.?t|later|snooze)\b|\?',
    );
    if (negativeOrQuestionGuard.hasMatch(lower)) {
      return null;
    }

    final takenPatterns = [
      RegExp(r'കഴിച്ചുകഴിഞ്ഞു|കഴിച്ചു\s*കഴിഞ്ഞു'),
      RegExp(r'കഴിച്ചിട്ടുണ്ട്'),
      RegExp(r'കഴിച്ചൂട്ടോ'),
      RegExp(r'കഴിച്ചു|കഴിച്ച്'),
      RegExp(r'എടുത്തിട്ടുണ്ട്|എടുത്തു'),
      RegExp(r'വിഴുങ്ങി'),
      RegExp(r'യെസ്|ഉവ്വ്|അതെ'),
      RegExp(r'\b(?:yes|took\s*it|took\s*the\s*medicine|already\s*taken|taken|marunnu\s*kazhichu|kazhichu)\b'),
    ];
    for (final p in takenPatterns) {
      if (p.hasMatch(lower)) {
        return 'taken';
      }
    }

    return null;
  }

  /// Extracts requested snooze duration in minutes from Malayalam/English speech.
  /// Returns [defaultMinutes] (or [MedicationReminderService.defaultSnoozeMinutes]) if not reliably specified.
  static int extractSnoozeMinutes(String userSpeech, {int? defaultMinutes}) {
    final fallback = defaultMinutes ?? MedicationReminderService.defaultSnoozeMinutes;
    final lower = userSpeech.trim().toLowerCase();
    if (lower.isEmpty) return fallback;

    // 1. Numeric hours
    final hrMatch = RegExp(r'(\d+)\s*(?:മണിക്കൂർ|മണിക്കൂറ|hours?|hrs?)(?=\s|$|[.,!?]|[^\w\u0d00-\u0d7f])').firstMatch(lower);
    if (hrMatch != null) {
      final mins = (int.tryParse(hrMatch.group(1) ?? '') ?? 0) * 60;
      if (mins >= 1 && mins <= 180) return mins;
    }

    // 2. Numeric minutes
    final minMatch = RegExp(r'(\d+)\s*(?:മിനിറ്റ്|മിനിട്ട്|മിനുട്ട്|minutes?|mins?|min)(?=\s|$|[.,!?]|[^\w\u0d00-\u0d7f])').firstMatch(lower);
    if (minMatch != null) {
      final mins = int.tryParse(minMatch.group(1) ?? '') ?? 0;
      if (mins >= 1 && mins <= 180) return mins;
    }

    // 3. Malayalam & English number words
    const wordDurations = <(String, int)>[
      ('അരമണിക്കൂർ', 30),
      ('അര മണിക്കൂർ', 30),
      ('half an hour', 30),
      ('ഒരു മണിക്കൂർ', 60),
      ('one hour', 60),
      ('രണ്ട് മണിക്കൂർ', 120),
      ('രണ്ടു മണിക്കൂർ', 120),
      ('നാൽപ്പത്തഞ്ച്', 45),
      ('നാല്പത്തഞ്ച്', 45),
      ('മുപ്പത്', 30),
      ('മുപ്പതു', 30),
      ('ഇരുപത്തഞ്ച്', 25),
      ('ഇരുപത്', 20),
      ('ഇരുപതു', 20),
      ('പതിനഞ്ച്', 15),
      ('പതിനഞ്ചു', 15),
      ('പത്ത്', 10),
      ('പത്തു', 10),
      ('അഞ്ച്', 5),
      ('അഞ്ചു', 5),
      ('thirty', 30),
      ('twenty', 20),
      ('fifteen', 15),
      ('ten', 10),
      ('five', 5),
    ];
    for (final (phrase, mins) in wordDurations) {
      if (lower.contains(phrase)) {
        return mins;
      }
    }

    return fallback;
  }

  static const List<String> _foodOrMealTerms = [
    'ദോശ', 'ഇഡ്ഡലി', 'ചോറ്', 'ചായ', 'കാപ്പി', 'ഭക്ഷണം', 'ആഹാരം',
    'വെള്ളം', 'പാൽ', 'കറി', 'ഉപ്പുമാവ്', 'അപ്പം', 'പുട്ട്', 'പഴം', 'ബിസ്കറ്റ്',
    'breakfast', 'lunch', 'dinner', 'tea', 'coffee', 'food', 'meal', 'water', 'rice', 'dosa', 'idli',
  ];

  static const List<String> _medicineTerms = [
    'മരുന്ന്', 'മരുന്നുകൾ', 'ഗുളിക', 'ഗുളികകൾ',
    'medicine', 'medicines', 'tablet', 'tablets', 'pill', 'capsule', 'syrup', 'dose',
  ];

  /// Processes natural language speech from conversation loop for medication acknowledgement
  Future<Map<String, dynamic>?> processSpeechInput({
    required String elderId,
    required String userSpeech,
    MedicationReminderItem? explicitReminder,
    String? token,
    String? baseUrl,
    http.Client? httpClient,
  }) async {
    final lower = userSpeech.trim().toLowerCase();
    final hasMedWord = _medicineTerms.any((t) => lower.contains(t));
    final hasFoodWord = _foodOrMealTerms.any((t) => lower.contains(t));

    // Check if we have an explicit/active reminder or recent unacknowledged reminder
    var reminder = explicitReminder ?? _activeReminder;
    if (reminder == null) {
      // Check SQLite for a recently delivered unacknowledged reminder (<= 15 min)
      final history = await LocalStorageService.getReminderHistory(elderId, limit: 5);
      final nowUtc = DateTime.now().toUtc();
      final unack = history.where((h) {
        if (h['delivery_status'] != 'delivered' ||
            h['adherence_status'] != 'not_acknowledged') {
          return false;
        }
        final refStr = (h['notification_delivered_at'] ?? h['scheduled_datetime'])?.toString();
        final refDt = refStr != null ? DateTime.tryParse(refStr)?.toUtc() : null;
        if (refDt == null) return false;
        final age = nowUtc.difference(refDt);
        return age.inSeconds >= -60 && age.inMinutes <= 15;
      }).toList();
      if (unack.isNotEmpty) {
        reminder = MedicationReminderItem.fromMap(unack.first);
      }
    }

    if (reminder == null) return null;

    final mentionsReminderMed = reminder.medicineName.isNotEmpty &&
        lower.contains(reminder.medicineName.toLowerCase());
    if (hasFoodWord && !hasMedWord && !mentionsReminderMed) {
      return null;
    }

    final intent = detectAdherenceIntent(userSpeech);
    if (intent == null) return null;

    final int? snoozeMins =
        intent == 'snoozed' ? extractSnoozeMinutes(userSpeech) : null;

    debugPrint("[ProactiveCare] Detected adherence intent '$intent' from speech: '$userSpeech' for ${reminder.medicineName}");

    await MedicationReminderService.instance.recordAdherenceResponse(
      elderId: elderId,
      item: reminder,
      response: intent == 'snoozed' ? 'remind_later' : intent,
      snoozeMinutes: snoozeMins,
      token: token,
      baseUrl: baseUrl,
      httpClient: httpClient,
    );

    clearActiveReminder();

    String replyMessage;
    if (intent == 'taken') {
      replyMessage = "മിടുക്കൻ! മരുന്ന് കഴിച്ച വിവരം ഞാൻ കുറിച്ചു വെച്ചിട്ടുണ്ട്.";
    } else if (intent == 'snoozed') {
      replyMessage = "ശരി, ഞാൻ $snoozeMins മിനിറ്റ് കഴിഞ്ഞ് വീണ്ടും ഓർമ്മിപ്പിക്കാം.";
    } else {
      // Safe response without recommending extra dose or altering dosage
      replyMessage = "ശരി, ഞാൻ ഇത് കുറിച്ചു വെച്ചിട്ടുണ്ട്. നിർദേശിച്ച അളവിൽ സമയമാകുമ്പോൾ കഴിക്കാൻ ശ്രദ്ധിക്കണേ. ഒരിക്കലും അധിക ഡോസ് കഴിക്കരുത്.";
    }

    return {
      'intent': intent,
      'reminder_id': reminder.reminderId,
      'snooze_minutes': snoozeMins,
      'response': replyMessage,
    };
  }

  // ---------------------------------------------------------------------------
  // BACKEND PROACTIVE CHECK-IN POLLING (NO UI DEPENDENCY)
  // ---------------------------------------------------------------------------

  void startBackendCheckinPolling({
    required String elderId,
    required String baseUrl,
    String? token,
    required bool Function() isConversationBusy,
    required Future<void> Function(Map<String, dynamic> checkin) onCheckinReceived,
    Duration interval = const Duration(seconds: 30),
  }) {
    stopBackendCheckinPolling();
    Future<void> poll() async {
      if (isConversationBusy()) return;
      final checkins = await fetchPendingProactiveCheckins(
        elderId: elderId,
        baseUrl: baseUrl,
        token: token,
      );
      for (final chk in checkins) {
        final chkId = chk['id']?.toString() ?? '';
        if (chkId.isEmpty || _deliveredCheckinIds.contains(chkId)) continue;
        if (isConversationBusy()) break;
        _deliveredCheckinIds.add(chkId);
        await onCheckinReceived(chk);
        await markCheckinDelivered(
          checkinId: chkId,
          baseUrl: baseUrl,
          token: token,
        );
        break;
      }
    }

    _proactiveInitialTimer = Timer(const Duration(seconds: 2), poll);
    _proactivePollTimer = Timer.periodic(interval, (_) => poll());
  }

  void stopBackendCheckinPolling() {
    _proactiveInitialTimer?.cancel();
    _proactiveInitialTimer = null;
    _proactivePollTimer?.cancel();
    _proactivePollTimer = null;
  }

  Future<List<Map<String, dynamic>>> fetchPendingProactiveCheckins({
    required String elderId,
    required String baseUrl,
    String? token,
    http.Client? httpClient,
  }) async {
    final client = httpClient ?? http.Client();
    try {
      final res = await client.get(
        Uri.parse('$baseUrl/api/proactive/pending/$elderId'),
        headers: {
          if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
        },
      ).timeout(const Duration(seconds: 5));
      if (res.statusCode == 200) {
        final data = jsonDecode(utf8.decode(res.bodyBytes));
        final list = data['checkins'] as List<dynamic>? ?? [];
        return list.map((e) => Map<String, dynamic>.from(e as Map)).toList();
      }
    } catch (e) {
      debugPrint('[ProactiveCare] Pending check-in poll warning: $e');
    } finally {
      if (httpClient == null) client.close();
    }
    return [];
  }

  Future<void> markCheckinDelivered({
    required String checkinId,
    required String baseUrl,
    String? token,
    http.Client? httpClient,
  }) async {
    final client = httpClient ?? http.Client();
    try {
      await client.post(
        Uri.parse('$baseUrl/api/proactive/$checkinId/delivered'),
        headers: {
          if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
        },
      ).timeout(const Duration(seconds: 4));
    } catch (_) {
    } finally {
      if (httpClient == null) client.close();
    }
  }
}

