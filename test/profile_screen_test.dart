import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart' as sqflite;
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:elderly_conv_copilot/screens/profile_screen.dart';
import 'package:elderly_conv_copilot/services/local_storage_service.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    await LocalStorageService.closeDatabase();
    LocalStorageService.customDatabasePath = sqflite.inMemoryDatabasePath;
    await LocalStorageService.clearSession();
  });

  tearDown(() async {
    await LocalStorageService.closeDatabase();
  });

  group('Elder Profile & Caregiver Details Tests', () {
    testWidgets('ProfileScreen renders saved elder information and caregiver section', (WidgetTester tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final initialData = {
        'elder_id': 'elder_test_1',
        'name': 'ശങ്കരൻ നായർ',
        'gender': 'male',
        'date_of_birth': '1948-06-15',
        'age': 78,
        'phone_number': '9847012345',
        'preferred_language': 'ml',
        'address': 'കോട്ടയം',
        'caregiver_name': 'അഞ്ജലി',
        'caregiver_relationship': 'മകൾ',
        'caregiver_phone': '9447123456',
        'caregiver_email': 'anjali@example.com',
        'caregiver_linking_code': 'CARE-123456',
      };

      await tester.pumpWidget(
        MaterialApp(
          home: ProfileScreen(
            session: const {
              'token': 'mock_token',
              'elder_id': 'elder_test_1',
              'name': 'ശങ്കരൻ നായർ',
              'caregiver_linking_code': 'CARE-123456',
            },
            initialProfile: initialData,
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 300));

      // Verify elder name is displayed
      expect(find.text('ശങ്കരൻ നായർ'), findsWidgets);
      // Verify gender formatted in Malayalam
      expect(find.text('പുരുഷൻ (Male)'), findsWidgets);
      // Verify age displayed
      expect(find.textContaining('78 വയസ്സ്'), findsOneWidget);
      // Verify phone displayed
      expect(find.text('9847012345'), findsOneWidget);
      // Verify caregiver details section
      expect(find.text('അഞ്ജലി'), findsOneWidget);
      expect(find.text('മകൾ'), findsOneWidget);
      expect(find.text('9447123456'), findsOneWidget);
      expect(find.text('anjali@example.com'), findsOneWidget);
    });

    testWidgets('Edit Profile modal opens, allows changing gender and saving', (WidgetTester tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final mockClient = MockClient((request) async {
        if (request.method == 'PUT' && request.url.path.contains('/api/auth/profile')) {
          final body = jsonDecode(request.body);
          return http.Response(
            jsonEncode({
              'elder_id': 'elder_test_2',
              'name': body['name'],
              'gender': body['gender'],
              'preferred_language': 'ml',
              'caregiver_linking_code': 'CARE-654321',
            }),
            200,
            headers: {'content-type': 'application/json'},
          );
        }
        return http.Response('{}', 200);
      });

      await tester.pumpWidget(
        MaterialApp(
          home: ProfileScreen(
            session: const {
              'token': 'mock_token',
              'elder_id': 'elder_test_2',
              'name': 'ലീല അമ്മ',
              'caregiver_linking_code': 'CARE-654321',
            },
            initialProfile: const {
              'elder_id': 'elder_test_2',
              'name': 'ലീല അമ്മ',
              'gender': null,
              'caregiver_linking_code': 'CARE-654321',
            },
            httpClient: mockClient,
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 300));

      // Open Edit Profile modal
      final editBtn = find.byKey(const Key('edit_profile_button'));
      expect(editBtn, findsOneWidget);
      await tester.ensureVisible(editBtn);
      await tester.tap(editBtn);
      await tester.pump(const Duration(milliseconds: 500));

      // Verify modal is open with all required gender choices
      expect(find.text('സ്ത്രീ (Female)'), findsOneWidget);
      expect(find.text('പുരുഷൻ (Male)'), findsOneWidget);
      expect(find.text('മറ്റുള്ളവ (Other)'), findsOneWidget);
      expect(find.text('പറയാൻ താല്പര്യമില്ല (Prefer not to say)'), findsOneWidget);
      expect(find.text('ഒഴിവാക്കുക (Clear / Unset)'), findsOneWidget);

      // Select female
      final femaleOption = find.text('സ്ത്രീ (Female)');
      await tester.ensureVisible(femaleOption);
      await tester.tap(femaleOption);
      await tester.pump(const Duration(milliseconds: 100));

      // Save changes
      final saveBtn = find.byKey(const Key('save_profile_button'));
      expect(saveBtn, findsOneWidget);
      await tester.ensureVisible(saveBtn);
      await tester.tap(saveBtn);

      // Advance frames until save finishes and bottom sheet closes
      for (int i = 0; i < 5; i++) {
        await tester.pump(const Duration(milliseconds: 200));
      }

      // Verify updated profile reflects female
      expect(find.text('സ്ത്രീ (Female)'), findsWidgets);
    });

    testWidgets('Edit Caregiver modal opens and updates caregiver details', (WidgetTester tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final mockClient = MockClient((request) async {
        if (request.method == 'PUT' && request.url.path.contains('/api/auth/caregiver')) {
          final body = jsonDecode(request.body);
          return http.Response(
            jsonEncode({
              'elder_id': 'elder_test_3',
              'name': 'നാരായണൻ',
              'caregiver_name': body['caregiver_name'],
              'caregiver_relationship': body['caregiver_relationship'],
              'caregiver_phone': body['caregiver_phone'],
              'caregiver_email': body['caregiver_email'],
              'caregiver_linking_code': 'CARE-111222',
            }),
            200,
            headers: {'content-type': 'application/json'},
          );
        }
        return http.Response('{}', 200);
      });

      await tester.pumpWidget(
        MaterialApp(
          home: ProfileScreen(
            session: const {
              'token': 'mock_token',
              'elder_id': 'elder_test_3',
              'name': 'നാരായണൻ',
              'caregiver_linking_code': 'CARE-111222',
            },
            initialProfile: const {
              'elder_id': 'elder_test_3',
              'name': 'നാരായണൻ',
              'caregiver_linking_code': 'CARE-111222',
            },
            httpClient: mockClient,
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 300));

      // Tap Edit Caregiver Details
      final editCgBtn = find.byKey(const Key('edit_caregiver_button'));
      expect(editCgBtn, findsOneWidget);
      await tester.ensureVisible(editCgBtn);
      await tester.tap(editCgBtn);
      await tester.pump(const Duration(milliseconds: 500));

      // Find caregiver name input and enter new name
      final nameField = find.byKey(const Key('caregiver_name_input'));
      expect(nameField, findsOneWidget);
      await tester.ensureVisible(nameField);
      await tester.enterText(nameField, 'ഡോ. രവി');
      await tester.pump(const Duration(milliseconds: 100));

      // Tap Save Caregiver
      final saveCgBtn = find.byKey(const Key('save_caregiver_button'));
      expect(saveCgBtn, findsOneWidget);
      await tester.ensureVisible(saveCgBtn);
      await tester.tap(saveCgBtn);

      // Advance frames until save finishes and bottom sheet closes
      for (int i = 0; i < 5; i++) {
        await tester.pump(const Duration(milliseconds: 200));
      }

      // Verify success snackbar or updated caregiver name appears
      expect(find.text('ഡോ. രവി'), findsWidgets);
    });

    test('LocalStorageService persists profile updates and restores session', () async {
      await LocalStorageService.saveSession(
        token: 'token_abc',
        elderId: 'elder_storage_1',
        name: 'രാഘവൻ',
        caregiverLinkingCode: 'CARE-777',
        gender: 'male',
        dateOfBirth: '1945-05-10',
        age: 81,
        phoneNumber: '9847000000',
        address: 'തൃശ്ശൂർ',
        caregiverName: 'സുരേഷ്',
        caregiverRelationship: 'മകൻ',
        caregiverPhone: '9447000000',
        caregiverEmail: 'suresh@example.com',
      );

      final session = await LocalStorageService.getActiveSession();
      expect(session, isNotNull);
      expect(session!['name'], 'രാഘവൻ');
      expect(session['gender'], 'male');
      expect(session['date_of_birth'], '1945-05-10');
      expect(session['age'], '81');
      expect(session['phone_number'], '9847000000');
      expect(session['caregiver_name'], 'സുരേഷ്');
      expect(session['caregiver_phone'], '9447000000');
    });

    test('LocalStorageService queues offline update when network fails', () async {
      final offlineClient = MockClient((request) async {
        throw http.ClientException("Network offline");
      });

      final result = await LocalStorageService.updateProfileWithSync(
        baseUrl: 'http://127.0.0.1:8000',
        token: 'token_abc',
        elderId: 'elder_offline_1',
        profileUpdates: {
          'name': 'ഓഫ്‌ലൈൻ നാമം',
          'gender': 'female',
        },
        httpClient: offlineClient,
      );

      // Verify success flag is true for offline optimistic save
      expect(result['success'], isTrue);
      expect(result['synced'], isFalse);

      // Verify queued in sync queue
      final queue = await LocalStorageService.getPendingSyncQueue();
      expect(queue.any((op) => op['action'] == 'update_profile'), isTrue);
    });
  });
}
