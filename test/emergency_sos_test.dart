import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart' as sqflite;
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:elderly_conv_copilot/screens/emergency_sos_dialog.dart';
import 'package:elderly_conv_copilot/services/local_storage_service.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUpAll(() {
    sqflite.sqfliteFfiInit();
    sqflite.databaseFactory = sqflite.databaseFactoryFfi;
  });

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    await LocalStorageService.closeDatabase();
    LocalStorageService.customDatabasePath = sqflite.inMemoryDatabasePath;
    await LocalStorageService.clearSession();
  });

  tearDown(() async {
    await LocalStorageService.closeDatabase();
  });

  void configureTesterSize(WidgetTester tester) {
    tester.view.physicalSize = const Size(1080, 2400);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() => tester.view.resetPhysicalSize());
  }

  group('Emergency SOS Feature - Flutter UI & Offline Resiliency Tests', () {
    testWidgets('EmergencySosDialog renders initial state and missing contact notice when phone is absent', (WidgetTester tester) async {
      configureTesterSize(tester);

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: EmergencySosDialog(
              elderId: 'elder_101',
              elderName: 'മാധവൻ നായർ',
              token: 'test_token',
              baseUrl: 'http://127.0.0.1:8000',
              caregiverName: null,
              caregiverPhone: null,
              onPlaySpeech: (text, {audioUrl}) async {},
            ),
          ),
        ),
      );
      await tester.pump();

      // Malayalam title & explanation
      expect(find.textContaining('അടിയന്തര സഹായം വേണമോ?'), findsOneWidget);
      expect(find.textContaining('കെയർഗിവറുടെ ഫോൺ നമ്പർ ചേർത്തിട്ടില്ല'), findsOneWidget);
      expect(find.byKey(const Key('confirm_send_sos_button')), findsOneWidget);
      expect(find.byKey(const Key('cancel_sos_dialog_button')), findsOneWidget);
    });

    testWidgets('EmergencySosDialog displays direct call button when caregiver phone is present', (WidgetTester tester) async {
      configureTesterSize(tester);

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: EmergencySosDialog(
              elderId: 'elder_101',
              elderName: 'മാധവൻ നായർ',
              token: 'test_token',
              baseUrl: 'http://127.0.0.1:8000',
              caregiverName: 'അനിൽ',
              caregiverPhone: '9447112233',
              onPlaySpeech: (text, {audioUrl}) async {},
            ),
          ),
        ),
      );
      await tester.pump();

      expect(find.byKey(const Key('sos_call_caregiver_button')), findsOneWidget);
      expect(find.textContaining('9447112233'), findsOneWidget);
    });

    testWidgets('Successful SOS alert triggers server dispatch, SQLite sync, and Malayalam voice feedback', (WidgetTester tester) async {
      configureTesterSize(tester);
      String? spokenTextReceived;
      String? audioUrlReceived;

      final mockClient = MockClient((request) async {
        if (request.url.path == '/api/emergency/sos') {
          final body = jsonDecode(request.body);
          expect(body['elder_id'], 'elder_101');
          return http.Response(
            jsonEncode({
              'status': 'alert_dispatched',
              'alert': {
                'id': 'alert_server_123',
                'elder_id': 'elder_101',
                'status': 'active',
              },
              'spoken_message': 'സഹായത്തിനായുള്ള സന്ദേശം കെയർഗിവർക്ക് അയച്ചിട്ടുണ്ട്. പേടിക്കേണ്ടതില്ല, ഉടൻ തന്നെ സഹായമെത്തും.',
              'audio_url': '/api/tts/stream?id=test',
            }),
            201,
            headers: {'content-type': 'application/json; charset=utf-8'},
          );
        }
        return http.Response('Not found', 404);
      });

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: EmergencySosDialog(
              elderId: 'elder_101',
              elderName: 'മാധവൻ നായർ',
              token: 'test_token',
              baseUrl: 'http://127.0.0.1:8000',
              caregiverName: 'അനിൽ',
              caregiverPhone: '9447112233',
              httpClient: mockClient,
              onPlaySpeech: (text, {audioUrl}) async {
                spokenTextReceived = text;
                audioUrlReceived = audioUrl;
              },
            ),
          ),
        ),
      );
      await tester.pump();

      // Tap Send SOS button
      await tester.ensureVisible(find.byKey(const Key('confirm_send_sos_button')));
      await tester.tap(find.byKey(const Key('confirm_send_sos_button')));
      await tester.pumpAndSettle();

      // Verify delivered status in Malayalam
      expect(find.textContaining('സഹായ സന്ദേശം എത്തിച്ചു!'), findsOneWidget);
      expect(find.textContaining('കെയർഗിവറുടെ ഡാഷ്‌ബോർഡിൽ അടിയന്തര അറിയിപ്പ് നൽകിയിട്ടുണ്ട്'), findsOneWidget);

      // Verify gender-neutral Malayalam voice feedback was invoked
      expect(spokenTextReceived, contains('സഹായത്തിനായുള്ള സന്ദേശം കെയർഗിവർക്ക് അയച്ചിട്ടുണ്ട്'));
      expect(audioUrlReceived, '/api/tts/stream?id=test');
    });

    testWidgets('Network failure stores alert in SQLite as pending and NEVER falsely claims delivery', (WidgetTester tester) async {
      configureTesterSize(tester);
      String? fallbackSpokenText;

      final failingClient = MockClient((request) async {
        throw const SocketException("Connection refused / Offline");
      });

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: EmergencySosDialog(
              elderId: 'elder_101',
              elderName: 'മാധവൻ നായർ',
              token: 'test_token',
              baseUrl: 'http://127.0.0.1:8000',
              caregiverName: 'അനിൽ',
              caregiverPhone: '9447112233',
              httpClient: failingClient,
              onPlaySpeech: (text, {audioUrl}) async {
                fallbackSpokenText = text;
              },
            ),
          ),
        ),
      );
      await tester.pump();

      // Trigger SOS while offline
      await tester.ensureVisible(find.byKey(const Key('confirm_send_sos_button')));
      await tester.tap(find.byKey(const Key('confirm_send_sos_button')));
      await tester.pumpAndSettle();

      // Must NOT claim delivered
      expect(find.textContaining('സഹായ സന്ദേശം എത്തിച്ചു!'), findsNothing);

      // Must clearly display offline warning and queued status in Malayalam
      expect(find.textContaining('ഓഫ്‌ലൈൻ സന്ദേശം'), findsOneWidget);
      expect(find.textContaining('ഇന്റർനെറ്റ് ലഭ്യമല്ല. സന്ദേശം ഫോണിൽ സുരക്ഷിതമായി സൂക്ഷിച്ചിട്ടുണ്ട്. നേരിട്ട് വിളിക്കുക!'), findsOneWidget);

      // Voice warning to call directly
      expect(fallbackSpokenText, contains('ഇന്റർനെറ്റ് കണക്ഷൻ ഇല്ലാത്തതിനാൽ'));

      // Verify local storage has pending alert recorded
      final pendingAlerts = await LocalStorageService.getPendingEmergencyAlerts('elder_101');
      expect(pendingAlerts.length, 1);
      expect(pendingAlerts.first['elder_id'], 'elder_101');
      expect(pendingAlerts.first['sync_status'], 'pending');

      // Now verify retry synchronization when connection is restored
      final syncedSuccessClient = MockClient((request) async {
        if (request.url.path == '/api/emergency/sos') {
          return http.Response(jsonEncode({'status': 'alert_dispatched'}), 200);
        }
        return http.Response('Not found', 404);
      });

      // Save session so sync can identify the elder
      await LocalStorageService.saveSession(
        elderId: 'elder_101',
        token: 'test_token',
        name: 'മാധവൻ നായർ',
        caregiverLinkingCode: 'CARE-101',
      );

      // Test retry sync
      final retryCount = await LocalStorageService.syncPendingEmergencyAlerts(
        'http://127.0.0.1:8000',
        'test_token',
        targetElderId: 'elder_101',
        httpClient: syncedSuccessClient,
      );
      expect(retryCount, 1);

      // Verify no pending alerts remain
      final remainingPending = await LocalStorageService.getPendingEmergencyAlerts('elder_101');
      expect(remainingPending.isEmpty, isTrue);
    });

    testWidgets('Cancellation dismisses dialog cleanly without triggering alert', (WidgetTester tester) async {
      configureTesterSize(tester);
      bool voiceTriggered = false;

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Builder(
              builder: (ctx) => ElevatedButton(
                onPressed: () => EmergencySosDialog.show(
                  ctx,
                  elderId: 'elder_101',
                  elderName: 'മാധവൻ നായർ',
                  token: 'test_token',
                  baseUrl: 'http://127.0.0.1:8000',
                  onPlaySpeech: (text, {audioUrl}) async {
                    voiceTriggered = true;
                  },
                ),
                child: const Text('Open'),
              ),
            ),
          ),
        ),
      );
      await tester.pump();

      // Open dialog
      await tester.tap(find.text('Open'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      expect(find.byType(EmergencySosDialog), findsOneWidget);

      // Tap Cancel button
      await tester.ensureVisible(find.byKey(const Key('cancel_sos_dialog_button')));
      await tester.tap(find.byKey(const Key('cancel_sos_dialog_button')));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      // Dialog is dismissed
      expect(find.byType(EmergencySosDialog), findsNothing);
      expect(voiceTriggered, isFalse);

      // No alert in local storage
      final pendingAlerts = await LocalStorageService.getPendingEmergencyAlerts('elder_101');
      expect(pendingAlerts.isEmpty, isTrue);
    });
  });
}
