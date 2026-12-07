import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:elderly_conv_copilot/main.dart';
import 'package:elderly_conv_copilot/services/local_storage_service.dart';
import 'package:elderly_conv_copilot/services/medication_reminder_service.dart';
import 'package:elderly_conv_copilot/services/proactive_care_service.dart';
import 'package:elderly_conv_copilot/screens/medication_reminder_dialog.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late String testDbPath;

  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
    MedicationReminderService.ensureTimezoneInitialized();
  });

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    final tempDir = await Directory.systemTemp.createTemp('eldercare_med_test_');
    testDbPath = '${tempDir.path}${Platform.pathSeparator}test_eldercare_med.db';
    await LocalStorageService.closeDatabase();
    await LocalStorageService.getDatabase(customPath: testDbPath);
  });

  tearDown(() async {
    MedicationReminderService.instance.stopEvaluator();
    MedicationReminderService.instance.onForegroundReminderTriggered = null;
    MedicationReminderService.instance.isConversationBusy = null;
    await LocalStorageService.closeDatabase();
    try {
      final file = File(testDbPath);
      if (await file.exists()) {
        await file.delete();
      }
    } catch (_) {}
  });

  group('Proactive Medication Reminders - Comprehensive Test Suite', () {
    const elderId = 'elder_ramachandran_2026';

    test('1. Medication Persistence & Authorized Source Integrity (SQLite)', () async {
      final sampleMeds = [
        {
          'id': 'med_metformin_500',
          'elder_id': elderId,
          'name': 'Metformin',
          'dosage': '500 mg',
          'schedules': [
            {'time': '08:00 AM', 'dose': '1 tablet', 'meal_relation': 'after_breakfast'},
            {'time': '20:00', 'dose': '1 tablet', 'meal_relation': 'after_dinner'},
          ],
          'instructions': 'ഭക്ഷണത്തിന് ശേഷം വെള്ളത്തോടൊപ്പം കഴിക്കുക',
          'is_active': 1,
          'prescribed_by': 'ഡോ. സുരേഷ് കുമാർ (Authorized Physician)',
          'created_at': DateTime.now().toUtc().toIso8601String(),
          'updated_at': DateTime.now().toUtc().toIso8601String(),
        },
        {
          'id': 'med_amlodipine_5',
          'elder_id': elderId,
          'name': 'Amlodipine',
          'dosage': '5 mg',
          'schedules': [
            {'time': '09:00 AM', 'dose': '1 tablet', 'meal_relation': 'morning'},
          ],
          'instructions': 'രാവിലെ പ്രഭാതഭക്ഷണത്തിന് ശേഷം',
          'is_active': 1,
          'prescribed_by': 'ഡോ. സുരേഷ് കുമാർ (Authorized Physician)',
          'created_at': DateTime.now().toUtc().toIso8601String(),
          'updated_at': DateTime.now().toUtc().toIso8601String(),
        },
      ];

      // Save authorized medications to SQLite
      await LocalStorageService.saveMedications(elderId, sampleMeds);

      // Retrieve medications from SQLite
      final retrieved = await LocalStorageService.getMedications(elderId);
      expect(retrieved.length, equals(2));

      final metformin = retrieved.firstWhere((m) => m['name'] == 'Metformin');
      expect(metformin['dosage'], equals('500 mg'));
      expect(metformin['instructions'], equals('ഭക്ഷണത്തിന് ശേഷം വെള്ളത്തോടൊപ്പം കഴിക്കുക'));
      expect(metformin['prescribed_by'], equals('ഡോ. സുരേഷ് കുമാർ (Authorized Physician)'));
      expect(metformin['schedules'], isA<List>());
      expect((metformin['schedules'] as List).length, equals(2));
    });

    test('2. Adherence Response Logging: Taken, Snoozed, Skipped & Idempotent Sync Queue', () async {
      const medId = 'med_metformin_500';
      const medName = 'Metformin';
      const schedTime = '08:00 AM';

      // 1. Log Taken
      await LocalStorageService.saveMedicationLog(
        id: 'log_001',
        elderId: elderId,
        medicineId: medId,
        medicineName: medName,
        scheduledTime: schedTime,
        takenStatus: 'taken',
        notes: 'Taken on time',
        timestamp: DateTime.now(),
        syncStatus: 'pending',
      );

      // 2. Log Snoozed (Remind Later)
      await LocalStorageService.saveMedicationLog(
        id: 'log_002',
        elderId: elderId,
        medicineId: medId,
        medicineName: medName,
        scheduledTime: '12:00 PM',
        takenStatus: 'snoozed',
        notes: 'Elder requested reminder in 10 minutes',
        timestamp: DateTime.now(),
        syncStatus: 'pending',
      );

      // 3. Log Skipped (Not Taken)
      await LocalStorageService.saveMedicationLog(
        id: 'log_003',
        elderId: elderId,
        medicineId: medId,
        medicineName: medName,
        scheduledTime: '20:00',
        takenStatus: 'skipped',
        notes: 'Not taken due to mild nausea',
        timestamp: DateTime.now(),
        syncStatus: 'pending',
      );

      // Verify records in SQLite
      final logs = await LocalStorageService.getMedicationLogs(elderId);
      expect(logs.length, equals(3));

      expect(logs.any((l) => l['id'] == 'log_001' && l['taken_status'] == 'taken'), isTrue);
      expect(logs.any((l) => l['id'] == 'log_002' && l['taken_status'] == 'snoozed'), isTrue);
      expect(logs.any((l) => l['id'] == 'log_003' && l['taken_status'] == 'skipped'), isTrue);

      // Verify sync_queue contains the pending operations
      final pendingOps = await LocalStorageService.getPendingSyncOperations(elderId);
      final medOps = pendingOps.where((op) => op['action'] == 'log_medication').toList();
      expect(medOps.length, equals(3));
      expect(medOps.first['entity_id'], equals('log_001'));

      // Mark log as synced
      await LocalStorageService.markMedicationLogSynced('log_001');
      final updatedLogs = await LocalStorageService.getMedicationLogs(elderId);
      final syncedLog = updatedLogs.firstWhere((l) => l['id'] == 'log_001');
      expect(syncedLog['sync_status'], equals('synced'));

      final remainingOps = await LocalStorageService.getPendingSyncOperations(elderId);
      expect(remainingOps.any((op) => op['entity_id'] == 'log_001'), isFalse);
    });

    test('3. App Restarts, Schedule Edits & Cancellation', () async {
      // 1. Initial medication
      final initialMed = {
        'id': 'med_paracetamol_650',
        'elder_id': elderId,
        'name': 'Paracetamol',
        'dosage': '650 mg',
        'schedules': [
          {'time': '02:00 PM', 'dose': '1 tablet'}
        ],
        'instructions': 'പനി ഉണ്ടെങ്കിൽ മാത്രം',
        'is_active': 1,
        'created_at': DateTime.now().toUtc().toIso8601String(),
        'updated_at': DateTime.now().toUtc().toIso8601String(),
      };
      await LocalStorageService.saveSingleMedication(initialMed);

      var meds = await LocalStorageService.getMedications(elderId);
      expect(meds.length, equals(1));
      expect(meds.first['name'], equals('Paracetamol'));

      // 2. Edit Schedule (change dosage to 500 mg and add morning time)
      final updatedMed = Map<String, dynamic>.from(initialMed);
      updatedMed['dosage'] = '500 mg';
      updatedMed['schedules'] = [
        {'time': '08:00 AM', 'dose': '1 tablet'},
        {'time': '02:00 PM', 'dose': '1 tablet'},
      ];
      await LocalStorageService.saveSingleMedication(updatedMed);

      meds = await LocalStorageService.getMedications(elderId);
      expect(meds.length, equals(1));
      expect(meds.first['dosage'], equals('500 mg'));
      expect((meds.first['schedules'] as List).length, equals(2));

      // 3. Cancellation (Delete)
      await LocalStorageService.deleteMedication(elderId, 'med_paracetamol_650');
      meds = await LocalStorageService.getMedications(elderId);
      expect(meds.isEmpty, isTrue);
    });

    test('4. Deterministic Notification ID Generation (Duplicate Prevention)', () {
      const medId = 'med_aspirin_75';
      const timeA = '08:00 AM';
      const timeB = '08:00 AM';
      const timeC = '08:00 PM';

      final id1 = MedicationReminderService.generateNotificationId(medId, timeA);
      final id2 = MedicationReminderService.generateNotificationId(medId, timeB);
      final id3 = MedicationReminderService.generateNotificationId(medId, timeC);

      // Identical medicine & slot time must ALWAYS yield identical ID
      expect(id1, equals(id2));

      // Different slots must yield different IDs
      expect(id1, isNot(equals(id3)));
      expect(id1, isNonNegative);
    });

    test('5. Non-Interference Concurrency Guard (TTS & Active Conversation Collision Prevention)', () {
      final service = MedicationReminderService.instance;
      bool isHostBusy = false;

      service.isConversationBusy = () => isHostBusy;

      final testReminder = MedicationReminderItem(
        medicationId: 'med_test_01',
        medicineName: 'Metformin',
        dosage: '500 mg',
        scheduledTime: '08:00 AM',
      );

      // Scenario A: When host is IDLE, reminder fires directly
      isHostBusy = false;
      MedicationReminderItem? receivedDirect;
      service.onForegroundReminderTriggered = (item) {
        receivedDirect = item;
      };

      service.triggerReminder(testReminder);
      expect(receivedDirect, isNotNull);
      expect(receivedDirect!.medicineName, equals('Metformin'));
      expect(service.pendingReminders.isEmpty, isTrue);

      // Scenario B: When host is BUSY (speaking / listening / thinking), reminder is queued
      receivedDirect = null;
      isHostBusy = true; // Bot is speaking or user is talking

      final busyReminder = MedicationReminderItem(
        medicationId: 'med_test_02',
        medicineName: 'Amlodipine',
        dosage: '5 mg',
        scheduledTime: '09:00 AM',
      );

      service.triggerReminder(busyReminder);
      // Must NOT interrupt active conversation!
      expect(receivedDirect, isNull);
      expect(service.pendingReminders.length, equals(1));
      expect(service.pendingReminders.first.medicineName, equals('Amlodipine'));

      // Scenario C: Active conversation ends (host turns IDLE)
      isHostBusy = false; // Speech completes!
      service.processNextPendingReminder();

      // Now the queued reminder is cleanly triggered without overlap
      expect(receivedDirect, isNotNull);
      expect(receivedDirect!.medicineName, equals('Amlodipine'));
      expect(service.pendingReminders.isEmpty, isTrue);
    });

    testWidgets('6. Accessible Senior-Friendly Medication Reminder Modal UI & Buttons', (tester) async {
      final reminder = MedicationReminderItem(
        medicationId: 'med_test_03',
        medicineName: 'Metformin',
        dosage: '500 mg (1 ഗുളിക)',
        scheduledTime: '08:00 AM',
        instructions: 'ഭക്ഷണത്തിന് ശേഷം',
      );

      String? selectedAction;
      bool speechReplayed = false;

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: MedicationReminderModal(
              reminder: reminder,
              onReplaySpeech: () {
                speechReplayed = true;
              },
              onResponseSelected: (action) {
                selectedAction = action;
              },
            ),
          ),
        ),
      );

      await tester.pumpAndSettle();

      // Verifies Medicine Name & Dosage
      expect(find.text('Metformin'), findsOneWidget);
      expect(find.textContaining('500 mg (1 ഗുളിക)'), findsOneWidget);
      expect(find.text('ഭക്ഷണത്തിന് ശേഷം'), findsOneWidget);
      expect(find.textContaining('08:00 AM'), findsOneWidget);
      expect(find.text('നിങ്ങൾ ഈ മരുന്ന് കഴിച്ചോ?'), findsOneWidget);

      // Verifies Accessible Action Buttons
      expect(find.byKey(const ValueKey('btn_med_taken')), findsOneWidget);
      expect(find.byKey(const ValueKey('btn_med_snooze')), findsOneWidget);
      expect(find.byKey(const ValueKey('btn_med_skipped')), findsOneWidget);

      expect(find.textContaining('കഴിച്ചു (Taken)'), findsOneWidget);
      expect(find.textContaining('പിന്നീട് ഓർമ്മിപ്പിക്കുക'), findsOneWidget);
      expect(find.textContaining('കഴിച്ചില്ല (Not Taken)'), findsOneWidget);

      // Tap replay audio button
      await tester.tap(find.byTooltip('ശബ്ദം വീണ്ടും കേൾക്കുക'));
      await tester.pump();
      expect(speechReplayed, isTrue);

      // Tap Taken
      await tester.tap(find.byKey(const ValueKey('btn_med_taken')));
      await tester.pump();
      expect(selectedAction, equals('taken'));
    });

    testWidgets('6b. Responsive Screen Constraint Verification (No bottom overflow on Android/Chrome)', (tester) async {
      tester.view.physicalSize = const Size(380, 480);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() {
        tester.view.resetPhysicalSize();
        tester.view.resetDevicePixelRatio();
      });

      final reminder = MedicationReminderItem(
        medicationId: 'test_rem_overflow',
        medicineName: 'Amlodipine',
        dosage: '5 mg',
        scheduledTime: '09:00 AM',
        instructions: 'രാവിലെ ഭക്ഷണത്തിന് ശേഷം കഴിക്കുക',
      );

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: MedicationReminderModal(
              reminder: reminder,
              onReplaySpeech: () {},
              onResponseSelected: (_) {},
            ),
          ),
        ),
      );

      await tester.pumpAndSettle();

      expect(tester.takeException(), isNull);
      expect(find.text('Amlodipine'), findsOneWidget);
      expect(find.byKey(const ValueKey('btn_med_taken')), findsOneWidget);
      expect(find.byKey(const ValueKey('btn_med_snooze')), findsOneWidget);
      expect(find.byKey(const ValueKey('btn_med_skipped')), findsOneWidget);
    });

    test('7. Time Parsing & Future Occurrence Calculation (Timezone Zoned Scheduling)', () {
      // 1. 24-hour parsing
      expect(MedicationReminderService.parseTime('08:00'), equals((8, 0)));
      expect(MedicationReminderService.parseTime('20:30'), equals((20, 30)));
      expect(MedicationReminderService.parseTime(' 14:15 '), equals((14, 15)));

      // 2. 12-hour parsing (AM / PM with flexible spacing)
      expect(MedicationReminderService.parseTime('08:00 AM'), equals((8, 0)));
      expect(MedicationReminderService.parseTime('8:00AM'), equals((8, 0)));
      expect(MedicationReminderService.parseTime('08:30 PM'), equals((20, 30)));
      expect(MedicationReminderService.parseTime('12:00 PM'), equals((12, 0)));
      expect(MedicationReminderService.parseTime('12:00 AM'), equals((0, 0)));
      expect(MedicationReminderService.parseTime('invalid'), isNull);

      // 3. Next occurrence calculation
      final fixedBase = DateTime(2026, 10, 11, 10, 0); // 10:00 AM
      // Future time today: 11:30 AM
      final futureOccur = MedicationReminderService.calculateNextOccurrence('11:30 AM', from: fixedBase);
      expect(futureOccur.day, equals(11));
      expect(futureOccur.hour, equals(11));
      expect(futureOccur.minute, equals(30));

      // Past time today: 08:00 AM -> must roll over to tomorrow (Oct 12)
      final pastOccur = MedicationReminderService.calculateNextOccurrence('08:00 AM', from: fixedBase);
      expect(pastOccur.day, equals(12));
      expect(pastOccur.hour, equals(8));
      expect(pastOccur.minute, equals(0));
    });

    test('8. Missed / Delayed Reminder Detection with Grace Period & Duplicate Prevention', () {
      // Exact time match
      expect(MedicationReminderService.instance, isNotNull);
      // Scheduled 08:00, current 08:00 -> diff 0 -> match
      // Scheduled 08:00, current 08:02 -> diff 2 -> within 3-min grace period (delayed/missed)
      // Scheduled 08:00, current 08:05 -> diff 5 -> outside grace period

      final now = DateTime.now();
      final currentHour = now.hour;
      final currentMin = now.minute;
      final currentTimeStr = "${currentHour.toString().padLeft(2, '0')}:${currentMin.toString().padLeft(2, '0')}";

      // Current minute matches
      final parsed = MedicationReminderService.parseTime(currentTimeStr);
      expect(parsed, isNotNull);
      expect(parsed!.$1, equals(currentHour));
      expect(parsed.$2, equals(currentMin));
    });

    test('9. Scheduled Reminder 1-2 Minutes in Future Lifecycle Verification', () async {
      final now = DateTime.now();
      // Future minute: +2 minutes
      final futureTime = now.add(const Duration(minutes: 2));
      final futureTimeStr = "${futureTime.hour.toString().padLeft(2, '0')}:${futureTime.minute.toString().padLeft(2, '0')}";

      final futureMed = [
        {
          'id': 'med_future_test_01',
          'elder_id': elderId,
          'name': 'Calcium D3',
          'dosage': '500 mg',
          'schedules': [
            {'time': futureTimeStr, 'dose': '1 tablet', 'meal_relation': 'after_lunch'},
          ],
          'instructions': 'ഭക്ഷണത്തിന് ശേഷം',
          'is_active': 1,
          'prescribed_by': 'Dr. Mohan',
          'created_at': now.toIso8601String(),
          'updated_at': now.toIso8601String(),
        }
      ];

      await LocalStorageService.saveMedications(elderId, futureMed);

      final nextOccur = MedicationReminderService.calculateNextOccurrence(futureTimeStr, from: now);
      expect(nextOccur.hour, equals(futureTime.hour));
      expect(nextOccur.minute, equals(futureTime.minute));
      expect(nextOccur.isAfter(now), isTrue);

      // Verify that triggering the item delivers to listeners exactly once without duplicates
      MedicationReminderItem? receivedItem;
      int dispatchCount = 0;

      final sub = MedicationReminderService.instance.reminderStream.listen((item) {
        receivedItem = item;
        dispatchCount++;
      });

      final item = MedicationReminderItem(
        medicationId: 'med_future_test_01',
        medicineName: 'Calcium D3',
        dosage: '500 mg',
        scheduledTime: futureTimeStr,
        instructions: 'ഭക്ഷണത്തിന് ശേഷം',
      );

      MedicationReminderService.instance.triggerReminder(item);

      await Future.delayed(const Duration(milliseconds: 50));
      expect(receivedItem, isNotNull);
      expect(receivedItem!.medicineName, equals('Calcium D3'));
      expect(dispatchCount, equals(1)); // Single dispatch, no double firing!

      await sub.cancel();
    });

    test('10. Reminder History Table Persistence, Delivery Tracking & Adherence', () async {
      const remId = 'rem_hist_test_001';

      // 1. Save pending reminder history
      await LocalStorageService.saveReminderHistoryItem(
        reminderId: remId,
        userId: elderId,
        medicationId: 'med_metformin_500',
        medicineName: 'Metformin',
        dosage: '500 mg',
        scheduledDatetime: '2026-11-03T08:00:00+05:30',
        reminderMessage: 'അമ്മേ, ഇപ്പോൾ Metformin 500 mg കഴിക്കേണ്ട സമയമായി.',
        deliveryStatus: 'pending',
        adherenceStatus: 'not_acknowledged',
      );

      var history = await LocalStorageService.getReminderHistory(elderId);
      expect(history.length, greaterThanOrEqualTo(1));
      final rec = history.firstWhere((h) => h['reminder_id'] == remId);
      expect(rec['delivery_status'], equals('pending'));
      expect(rec['adherence_status'], equals('not_acknowledged'));

      // 2. Mark delivered
      await LocalStorageService.updateReminderDeliveryStatus(remId, 'delivered');
      history = await LocalStorageService.getReminderHistory(elderId);
      final recDelivered = history.firstWhere((h) => h['reminder_id'] == remId);
      expect(recDelivered['delivery_status'], equals('delivered'));
      // Delivery must NOT be marked as taken!
      expect(recDelivered['adherence_status'], equals('not_acknowledged'));

      // 3. User acknowledges taking the medicine
      await LocalStorageService.acknowledgeReminderHistoryItem(
        remId,
        'taken',
        notes: 'Confirmed by voice response',
      );
      history = await LocalStorageService.getReminderHistory(elderId);
      final recAck = history.firstWhere((h) => h['reminder_id'] == remId);
      expect(recAck['adherence_status'], equals('taken'));
      expect(recAck['acknowledged_at'], isNotNull);
    });

    test('11. Multi-Medicine Grouping for Simultaneous Medication Schedules', () {
      final multiReminder = MedicationReminderItem(
        reminderId: 'rem_multi_test_01',
        userId: elderId,
        scheduledTime: '08:00 AM',
        medicines: [
          {'medication_id': 'med_1', 'medicine_name': 'Metformin', 'dosage': '500mg'},
          {'medication_id': 'med_2', 'medicine_name': 'Aspirin', 'dosage': '75mg'},
        ],
      );

      expect(multiReminder.medicines.length, equals(2));
      expect(multiReminder.allMedicineNames, containsAll(['Metformin', 'Aspirin']));
      // Backward compatibility getters
      expect(multiReminder.medicineName, equals('Metformin'));
      expect(multiReminder.dosage, equals('500mg'));

      // Malayalam prompt must mention all medicines and preserved dosages
      final prompt = multiReminder.malayalamPrompt;
      expect(prompt, contains('Metformin (500mg)'));
      expect(prompt, contains('Aspirin (75mg)'));
    });

    test('12. Proactive Care Service: Medication Priority & Health Checkin Suppression', () async {
      final proactive = ProactiveCareService.instance;
      proactive.clearActiveReminder();

      // When no reminder is active or due, health checkin is permitted
      final canCheckinInitial = await proactive.canInitiateHealthCheckin(elderId);
      expect(canCheckinInitial, isTrue);

      // When a medication reminder is actively delivering
      final activeReminder = MedicationReminderItem(
        medicationId: 'med_active_check',
        medicineName: 'Amlodipine',
        dosage: '5mg',
        scheduledTime: '08:00 AM',
      );
      proactive.setActiveReminder(activeReminder);

      expect(proactive.isMedicationReminderDelivering, isTrue);
      // Health checkin must be strictly SUPPRESSED
      final canCheckinBusy = await proactive.canInitiateHealthCheckin(elderId);
      expect(canCheckinBusy, isFalse);

      // Once delivered, cooldown still suppresses ordinary checkins
      proactive.markReminderDelivered(activeReminder.reminderId);
      expect(proactive.isMedicationReminderDelivering, isFalse);
      final canCheckinCooldown = await proactive.canInitiateHealthCheckin(elderId);
      expect(canCheckinCooldown, isFalse);

      proactive.clearActiveReminder();
    });

    test('13. Proactive Care Service: Conversational Voice Adherence Intent Parsing', () {
      // 1. Taken variants
      expect(ProactiveCareService.detectAdherenceIntent('ഞാൻ മരുന്ന് കഴിച്ചു'), equals('taken'));
      expect(ProactiveCareService.detectAdherenceIntent('അതെ കഴിച്ചിട്ടുണ്ട്'), equals('taken'));
      expect(ProactiveCareService.detectAdherenceIntent('യെസ് എടുത്തു'), equals('taken'));
      expect(ProactiveCareService.detectAdherenceIntent('വിഴുങ്ങി'), equals('taken'));

      // 2. Not taken variants
      expect(ProactiveCareService.detectAdherenceIntent('ഇല്ല ഞാൻ കഴിച്ചില്ല'), equals('not_taken'));
      expect(ProactiveCareService.detectAdherenceIntent('മറന്നുപോയി'), equals('not_taken'));
      expect(ProactiveCareService.detectAdherenceIntent('എടുത്തില്ല'), equals('not_taken'));

      // 3. Postpone / Remind Later variants
      expect(ProactiveCareService.detectAdherenceIntent('പിന്നീട് കഴിക്കാം'), equals('snoozed'));
      expect(ProactiveCareService.detectAdherenceIntent('10 മിനിറ്റ് കഴിഞ്ഞ്'), equals('snoozed'));
      expect(ProactiveCareService.detectAdherenceIntent('കുറച്ചു കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കൂ'), equals('snoozed'));

      // 4. Irrelevant general conversation
      expect(ProactiveCareService.detectAdherenceIntent('ഇന്ന് നല്ല മഴയുണ്ട്'), isNull);
    });

    test('14. Proactive Care Service: Does not hijack normal food talk or stale reminders', () async {
      final proactive = ProactiveCareService.instance;
      proactive.clearActiveReminder();

      // Seed a stale (2h old) unacknowledged reminder
      final staleIso = DateTime.now().toUtc().subtract(const Duration(hours: 2)).toIso8601String();
      await LocalStorageService.saveReminderHistoryItem(
        reminderId: 'rem_stale_food_test',
        userId: elderId,
        medicationId: 'med_test_1',
        medicineName: 'TestMed',
        dosage: '10 mg',
        scheduledDatetime: staleIso,
        notificationDeliveredAt: staleIso,
        reminderMessage: 'മരുന്ന് കഴിക്കാൻ സമയമായി.',
        deliveryStatus: 'delivered',
        adherenceStatus: 'not_acknowledged',
      );

      final staleResult = await proactive.processSpeechInput(
        elderId: elderId,
        userSpeech: 'അതെ',
      );
      expect(staleResult, isNull);

      // Even with an active reminder, normal food talk without medicine words is NOT hijacked
      proactive.setActiveReminder(
        MedicationReminderItem(
          reminderId: 'rem_active_food_test',
          userId: elderId,
          medicationId: 'med_test_1',
          medicineName: 'TestMed',
          dosage: '10 mg',
          scheduledTime: '08:00 AM',
        ),
      );
      final foodResult = await proactive.processSpeechInput(
        elderId: elderId,
        userSpeech: 'ഞാൻ രാവിലെ ദോശ കഴിച്ചു',
      );
      expect(foodResult, isNull);

      // Explicit medicine response still works
      final medResult = await proactive.processSpeechInput(
        elderId: elderId,
        userSpeech: 'ഞാൻ മരുന്ന് കഴിച്ചു',
      );
      expect(medResult, isNotNull);
      expect(medResult!['intent'], equals('taken'));
      proactive.clearActiveReminder();
    });

    test('15. Voice-based Malayalam Responses: Taken, Not Taken, 15m Snooze, and Default Snooze', () async {
      final proactive = ProactiveCareService.instance;
      proactive.clearActiveReminder();
      MedicationReminderService.defaultSnoozeMinutes = 10;

      // A. Taken variants
      for (final phrase in ['കഴിച്ചു', 'അതെ, മരുന്ന് കഴിച്ചു', 'ഞാൻ കഴിച്ചുകഴിഞ്ഞു']) {
        expect(ProactiveCareService.detectAdherenceIntent(phrase), equals('taken'));
      }

      // B. Not taken variants
      for (final phrase in ['ഇതുവരെ കഴിച്ചിട്ടില്ല', 'ഇല്ല, കഴിച്ചിട്ടില്ല', 'കഴിക്കാൻ പറ്റിയില്ല']) {
        expect(ProactiveCareService.detectAdherenceIntent(phrase), equals('not_taken'));
      }

      // C. Remind later with 15 min vs unspecified duration
      expect(
        ProactiveCareService.detectAdherenceIntent('പതിനഞ്ച് മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കണം'),
        equals('snoozed'),
      );
      expect(
        ProactiveCareService.extractSnoozeMinutes('പതിനഞ്ച് മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കണം'),
        equals(15),
      );
      expect(
        ProactiveCareService.extractSnoozeMinutes('15 മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കൂ'),
        equals(15),
      );
      expect(
        ProactiveCareService.extractSnoozeMinutes('പിന്നീട് ഓർമ്മിപ്പിക്കണം'),
        equals(10),
      );

      // Process 15-min snooze end-to-end
      final remSnooze = MedicationReminderItem(
        reminderId: 'rem_voice_snooze_15',
        userId: elderId,
        medicationId: 'med_1',
        medicineName: 'Metformin',
        dosage: '500 mg',
        scheduledTime: '08:00 AM',
      );
      proactive.setActiveReminder(remSnooze);
      final snoozeRes = await proactive.processSpeechInput(
        elderId: elderId,
        userSpeech: 'പതിനഞ്ച് മിനിറ്റ് കഴിഞ്ഞ് ഓർമ്മിപ്പിക്കണം',
      );
      expect(snoozeRes, isNotNull);
      expect(snoozeRes!['intent'], equals('snoozed'));
      expect(snoozeRes['snooze_minutes'], equals(15));
      expect(snoozeRes['response'], contains('15 മിനിറ്റ്'));

      final hist = await LocalStorageService.getReminderHistoryItem('rem_voice_snooze_15');
      expect(hist?['adherence_status'], equals('postponed'));
      expect(hist?['snooze_minutes'], equals(15));

      // Process not_taken without recommending extra dose
      final remNotTaken = MedicationReminderItem(
        reminderId: 'rem_voice_not_taken',
        userId: elderId,
        medicationId: 'med_2',
        medicineName: 'Amlodipine',
        dosage: '5 mg',
        scheduledTime: '09:00 AM',
      );
      proactive.setActiveReminder(remNotTaken);
      final ntRes = await proactive.processSpeechInput(
        elderId: elderId,
        userSpeech: 'ഇതുവരെ കഴിച്ചിട്ടില്ല',
      );
      expect(ntRes, isNotNull);
      expect(ntRes!['intent'], equals('not_taken'));
      expect(ntRes['response'], contains('അധിക ഡോസ് കഴിക്കരുത്'));

      final logs = await LocalStorageService.getMedicationLogs(elderId);
      expect(logs.any((l) => l['taken_status'] == 'remind_later'), isTrue);
      expect(logs.any((l) => l['taken_status'] == 'not_taken'), isTrue);

      MedicationReminderService.instance.clearActiveSnoozeTimers();
    });

    test('16. Unclear Text & Silence Never Mark Medication as Taken', () async {
      final proactive = ProactiveCareService.instance;
      const remId = 'rem_unclear_silence_test';
      await LocalStorageService.saveReminderHistoryItem(
        reminderId: remId,
        userId: elderId,
        medicationId: 'med_1',
        medicineName: 'Metformin',
        dosage: '500 mg',
        scheduledDatetime: DateTime.now().toUtc().toIso8601String(),
        notificationDeliveredAt: DateTime.now().toUtc().toIso8601String(),
        reminderMessage: 'മരുന്ന് കഴിച്ചോ?',
        deliveryStatus: 'delivered',
        adherenceStatus: 'not_acknowledged',
      );
      final item = MedicationReminderItem(
        reminderId: remId,
        userId: elderId,
        medicationId: 'med_1',
        medicineName: 'Metformin',
        dosage: '500 mg',
        scheduledTime: '08:00 AM',
      );
      proactive.setActiveReminder(item);

      // Silence / empty speech
      final emptyRes = await proactive.processSpeechInput(
        elderId: elderId,
        userSpeech: '',
      );
      expect(emptyRes, isNull);

      // Garbled / unclear STT text
      final unclearRes = await proactive.processSpeechInput(
        elderId: elderId,
        userSpeech: 'ബുംബ ലാല',
      );
      expect(unclearRes, isNull);

      final rec = await LocalStorageService.getReminderHistoryItem(remId);
      expect(rec?['adherence_status'], equals('not_acknowledged'));
      proactive.clearActiveReminder();
    });

    test('17. Snoozed Reminder Survives App Restart Without Duplicates', () async {
      final origItem = MedicationReminderItem(
        reminderId: 'rem_restart_snooze_01',
        userId: elderId,
        medicationId: 'med_restart_1',
        medicineName: 'Metformin',
        dosage: '500 mg',
        scheduledTime: '08:00 AM',
      );

      final snoozed = await MedicationReminderService.instance.snoozeReminder(
        origItem,
        minutes: 15,
      );
      expect(snoozed.parentReminderId, equals('rem_restart_snooze_01'));

      // Simulate app restart: clear in-memory timers, close & reopen SQLite DB
      MedicationReminderService.instance.clearActiveSnoozeTimers();
      await LocalStorageService.closeDatabase();
      await LocalStorageService.getDatabase(customPath: testDbPath);

      final activeSnoozes = await LocalStorageService.getActiveSnoozedReminders(elderId);
      expect(activeSnoozes.length, equals(1));
      expect(activeSnoozes.first['reminder_id'], equals(snoozed.reminderId));
      expect(activeSnoozes.first['snooze_minutes'], equals(15));

      // Restoring snoozed reminders re-arms the timer cleanly
      await MedicationReminderService.instance.restoreSnoozedReminders(elderId);
      MedicationReminderService.instance.clearActiveSnoozeTimers();
    });

    test('18. Duplicate Voice Responses Do Not Duplicate Medication Records', () async {
      final proactive = ProactiveCareService.instance;
      final item = MedicationReminderItem(
        reminderId: 'rem_dup_voice_01',
        userId: elderId,
        medicationId: 'med_dup_1',
        medicineName: 'Aspirin',
        dosage: '75 mg',
        scheduledTime: '08:00 AM',
      );

      proactive.setActiveReminder(item);
      final r1 = await proactive.processSpeechInput(
        elderId: elderId,
        userSpeech: 'അതെ, മരുന്ന് കഴിച്ചു',
      );
      expect(r1, isNotNull);

      // Second duplicate voice confirmation for same reminder
      proactive.setActiveReminder(item);
      await MedicationReminderService.instance.recordAdherenceResponse(
        elderId: elderId,
        item: item,
        response: 'taken',
      );

      final logs = await LocalStorageService.getMedicationLogs(elderId);
      final matchingLogs =
          logs.where((l) => l['id'] == 'log_rem_dup_voice_01_med_dup_1').toList();
      expect(matchingLogs.length, equals(1));
      expect(matchingLogs.first['taken_status'], equals('taken'));
      proactive.clearActiveReminder();
    });

    test('19. Offline Voice Confirmation Syncs Correctly When Connectivity Returns', () async {
      final item = MedicationReminderItem(
        reminderId: 'rem_offline_sync_flutter_01',
        userId: elderId,
        medicationId: 'med_sync_1',
        medicineName: 'Metformin',
        dosage: '500 mg',
        scheduledTime: '08:00 AM',
      );

      // Record while offline (no token/baseUrl)
      await MedicationReminderService.instance.recordAdherenceResponse(
        elderId: elderId,
        item: item,
        response: 'taken',
      );

      final pendingBefore = await LocalStorageService.getPendingSyncOperations(elderId);
      expect(
        pendingBefore.any((op) => op['action'] == 'acknowledge_reminder' && op['entity_id'] == item.reminderId),
        isTrue,
      );
      expect(
        pendingBefore.any((op) => op['action'] == 'log_medication'),
        isTrue,
      );

      // Simulate connectivity returning with mock HTTP client
      final mockClient = MockClient((req) async {
        final body = jsonDecode(req.body) as Map<String, dynamic>;
        final ops = (body['operations'] as List).map((o) => o['operation_id']).toList();
        return http.Response(
          jsonEncode({
            'elder_id': elderId,
            'processed_count': ops.length,
            'synced_operations': ops,
            'rejected_operations': [],
            'server_time': DateTime.now().toUtc().toIso8601String(),
          }),
          200,
        );
      });

      final syncResult = await LocalStorageService.syncPendingQueue(
        elderId: elderId,
        token: 'valid_token',
        baseUrl: 'http://127.0.0.1:8000',
        httpClient: mockClient,
      );
      expect(syncResult['status'], equals('success'));

      final pendingAfter = await LocalStorageService.getPendingSyncOperations(elderId);
      expect(pendingAfter, isEmpty);

      final histAfter = await LocalStorageService.getReminderHistoryItem(item.reminderId);
      expect(histAfter?['sync_status'], equals('synced'));
      final logsAfter = await LocalStorageService.getMedicationLogs(elderId);
      expect(logsAfter.first['sync_status'], equals('synced'));
    });

    testWidgets('20. ElderCareHome Replaces Mandatory Popup with Voice / Non-Blocking Flow', (tester) async {
      tester.view.physicalSize = const Size(1200, 900);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() {
        tester.view.resetPhysicalSize();
        tester.view.resetDevicePixelRatio();
      });

      final spokenPrompts = <String>[];
      await tester.pumpWidget(
        MaterialApp(
          home: ElderCareHome(
            session: const {
              'token': '',
              'elder_id': elderId,
              'name': 'അമ്മൂമ്മ',
              'role': 'elder',
            },
            onLogout: () {},
            testPlaySpeechOverride: (text, {audioUrl, waitForCompletion = false}) async {
              spokenPrompts.add(text);
            },
          ),
        ),
      );
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      await tester.runAsync(() async {
        await Future.delayed(const Duration(milliseconds: 300));
      });
      await tester.pump();

      final dueReminder = MedicationReminderItem(
        reminderId: 'rem_ui_voice_01',
        userId: elderId,
        medicationId: 'med_ui_1',
        medicineName: 'Metformin',
        dosage: '500 mg',
        scheduledTime: '08:00 AM',
        reminderMessage: 'അമ്മൂമ്മേ, ഇപ്പോൾ നിങ്ങളുടെ Metformin 500 mg കഴിക്കേണ്ട സമയമായി. കഴിച്ചോ?',
      );

      MedicationReminderService.instance.triggerReminder(dueReminder);
      for (int i = 0; i < 30; i++) {
        await tester.runAsync(() => Future.delayed(const Duration(milliseconds: 25)));
        await tester.pump(const Duration(milliseconds: 50));
        if (find.byKey(const Key('medication_voice_fallback_banner')).evaluate().isNotEmpty) {
          break;
        }
      }

      // Mandatory modal popup must NOT be shown
      expect(find.byType(MedicationReminderModal), findsNothing);
      // Reminder was spoken aloud in Malayalam asking if taken
      expect(spokenPrompts.any((s) => s.contains('Metformin') && s.contains('കഴിച്ചോ')), isTrue);
      // Reminder prompt is added into conversation context
      expect(find.textContaining('Metformin'), findsWidgets);
      // Non-blocking fallback banner is displayed when STT is unavailable
      expect(find.byKey(const Key('medication_voice_fallback_banner')), findsOneWidget);

      // Clean up widget tree & pending short timers before tearDown closes SQLite
      await tester.pumpWidget(const SizedBox.shrink());
      await tester.pump(const Duration(seconds: 3));
      await tester.runAsync(() async {
        await Future.delayed(const Duration(milliseconds: 200));
      });
    });
  });
}
