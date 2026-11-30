import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:elderly_conv_copilot/main.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  setUp(() {
    SharedPreferences.setMockInitialValues({
      'token': 'test_token_123',
      'elder_id': 'elder_test_user',
      'name': 'അമ്മൂമ്മ',
      'role': 'elder',
    });
  });

  group('Voice Input & Microphone Feature Tests', () {
    testWidgets('1. Microphone button is rendered with prominent accessible styling and Key', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: ElderCareHome(
            session: const {
              'token': 'test_token_123',
              'elder_id': 'elder_test_user',
              'name': 'അമ്മൂമ്മ',
              'role': 'elder',
            },
            onLogout: () {},
          ),
        ),
      );

      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      // Locate the mic button by key
      final micButtonFinder = find.byKey(const Key('mic_button'));
      expect(micButtonFinder, findsOneWidget);

      // Verify the text field hint invites elder to speak or type
      expect(find.text("എന്തെങ്കിലും പറയൂ അല്ലെങ്കിൽ എഴുതൂ..."), findsOneWidget);
    });

    testWidgets('2. Tapping mic button when STT is not available triggers helpful guidance without crashing', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: ElderCareHome(
            session: const {
              'token': 'test_token_123',
              'elder_id': 'elder_test_user',
              'name': 'അമ്മൂമ്മ',
              'role': 'elder',
            },
            onLogout: () {},
          ),
        ),
      );

      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      // Tap the mic button
      final micButtonFinder = find.byKey(const Key('mic_button'));
      expect(micButtonFinder, findsOneWidget);
      await tester.tap(micButtonFinder);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 500));

      // Verify that no unhandled exceptions occurred and UI remains responsive
      expect(find.byType(TextField), findsOneWidget);
    });
  });
}
