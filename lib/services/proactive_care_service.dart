import 'dart:async';
import 'package:flutter/foundation.dart';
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

  /// Parses conversational Malayalam speech to extract medication adherence intent
  /// Returns: 'taken', 'not_taken', 'snoozed', or null if unrelated.
  static String? detectAdherenceIntent(String userSpeech) {
    final lower = userSpeech.trim().toLowerCase();

    // 1. TAKEN (കഴിച്ചു / എടുത്തു / വിഴുങ്ങി / യെസ് / അതെ)
    final takenPatterns = [
      RegExp(r'കഴിച്ചു'),
      RegExp(r'കഴിച്ചിട്ടുണ്ട്'),
      RegExp(r'കഴിച്ചുകഴിഞ്ഞു'),
      RegExp(r'എടുത്തു'),
      RegExp(r'വിഴുങ്ങി'),
      RegExp(r'യെസ്'),
      RegExp(r'അതെ'),
      RegExp(r'ഉവ്വ്'),
      RegExp(r'മരുന്ന് കഴിച്ചു'),
      RegExp(r'കഴിച്ചൂട്ടോ'),
    ];
    // Guard against negative qualifiers like "ഇല്ല കഴിച്ചില്ല"
    final negativeCheck = RegExp(r'കഴിച്ചില്ല|ഇല്ല|വേണ്ട|മറന്നു');

    for (final p in takenPatterns) {
      if (p.hasMatch(lower) && !negativeCheck.hasMatch(lower)) {
        return 'taken';
      }
    }

    // 2. NOT TAKEN (കഴിച്ചില്ല / ഇല്ല / മറന്നു / എടുത്തില്ല / കഴിക്കില്ല)
    final notTakenPatterns = [
      RegExp(r'കഴിച്ചില്ല'),
      RegExp(r'ഇല്ല'),
      RegExp(r'എടുത്തില്ല'),
      RegExp(r'മറന്നു'),
      RegExp(r'വേണ്ട'),
      RegExp(r'കഴിക്കില്ല'),
      RegExp(r'കഴിക്കാൻ പറ്റിയില്ല'),
    ];
    for (final p in notTakenPatterns) {
      if (p.hasMatch(lower)) {
        return 'not_taken';
      }
    }

    // 3. SNOOZE / REMIND LATER (പിന്നീട് / പിന്നെ / കുറച്ചു കഴിഞ്ഞ് / ശേഷം)
    final snoozePatterns = [
      RegExp(r'പിന്നീട്'),
      RegExp(r'പിന്നെ'),
      RegExp(r'കുറച്ചു കഴിഞ്ഞ്'),
      RegExp(r'ഇപ്പൊ വേണ്ട'),
      RegExp(r'ശേഷം'),
      RegExp(r'10 മിനിറ്റ്'),
      RegExp(r'അല്പം കഴിഞ്ഞ്'),
      RegExp(r'പിന്നെ കഴിക്കാം'),
    ];
    for (final p in snoozePatterns) {
      if (p.hasMatch(lower)) {
        return 'snoozed';
      }
    }

    return null;
  }

  /// Processes natural language speech from conversation loop for medication acknowledgement
  Future<Map<String, dynamic>?> processSpeechInput({
    required String elderId,
    required String userSpeech,
    String? token,
    String? baseUrl,
  }) async {
    // Check if we have an active reminder or recent unacknowledged reminder
    var reminder = _activeReminder;
    if (reminder == null) {
      // Check SQLite for today's most recent unacknowledged delivered reminder
      final history = await LocalStorageService.getReminderHistory(elderId, limit: 5);
      final unack = history.where((h) =>
          h['delivery_status'] == 'delivered' &&
          h['adherence_status'] == 'not_acknowledged').toList();
      if (unack.isNotEmpty) {
        reminder = MedicationReminderItem.fromMap(unack.first);
      }
    }

    if (reminder == null) return null;

    final intent = detectAdherenceIntent(userSpeech);
    if (intent == null) return null;

    debugPrint("[ProactiveCare] Detected adherence intent '$intent' from speech: '$userSpeech' for ${reminder.medicineName}");

    await MedicationReminderService.instance.recordAdherenceResponse(
      elderId: elderId,
      item: reminder,
      response: intent,
      token: token,
      baseUrl: baseUrl,
    );

    clearActiveReminder();

    String replyMessage;
    if (intent == 'taken') {
      replyMessage = "മിടുക്കൻ! മരുന്ന് കഴിച്ച വിവരം ഞാൻ കുറിച്ചു വെച്ചിട്ടുണ്ട്.";
    } else if (intent == 'snoozed') {
      replyMessage = "ശരി, ഞാൻ 10 മിനിറ്റ് കഴിഞ്ഞ് വീണ്ടും ഓർമ്മിപ്പിക്കാം.";
    } else {
      // Safe response without recommending extra dose
      replyMessage = "ശരി, ഞാൻ ഇത് കുറിച്ചു വെച്ചിട്ടുണ്ട്. ഓർമ്മ വരുമ്പോൾ കഴിക്കാൻ ശ്രദ്ധിക്കണേ.";
    }

    return {
      'intent': intent,
      'reminder_id': reminder.reminderId,
      'response': replyMessage,
    };
  }
}

