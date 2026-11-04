import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:elderly_conv_copilot/main.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  group('Medicine OCR Camera & Photo Selection Tests', () {
    testWidgets('Chat input area contains Camera and Gallery icon buttons', (WidgetTester tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: ElderCareHome(
            session: const {
              'token': 'test_token',
              'elder_id': 'elder_ocr_1',
              'name': 'ശങ്കരൻ മാഷ്',
              'caregiver_linking_code': 'CARE-999',
            },
            onLogout: () {},
          ),
        ),
      );
      await tester.pump();

      // Verify presence of Camera button
      final cameraFinder = find.byKey(const Key('camera_button'));
      expect(cameraFinder, findsOneWidget);
      expect(find.byIcon(Icons.camera_alt_rounded), findsOneWidget);

      // Verify presence of Gallery button
      final galleryFinder = find.byKey(const Key('gallery_button'));
      expect(galleryFinder, findsOneWidget);
      expect(find.byIcon(Icons.photo_library_rounded), findsOneWidget);

      // Initially no preview banner is shown
      expect(find.byKey(const Key('image_preview_banner')), findsNothing);
    });

    testWidgets('Simulating selected medicine image shows preview banner with Retake, Replace, and Cancel', (WidgetTester tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: ElderCareHome(
            session: const {
              'token': 'test_token',
              'elder_id': 'elder_ocr_2',
              'name': 'ശങ്കരൻ മാഷ്',
            },
            onLogout: () {},
          ),
        ),
      );
      await tester.pump();

      // Access state to inject test image bytes
      final state = tester.state(find.byType(ElderCareHome)) as dynamic;
      expect(state, isNotNull);

      // 1x1 transparent png bytes for mock thumbnail
      final dummyBytes = Uint8List.fromList([
        0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0x00, 0x00, 0x00, 0x0D,
        0x49, 0x48, 0x44, 0x52, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01,
        0x08, 0x06, 0x00, 0x00, 0x00, 0x1F, 0x15, 0xC4, 0x89, 0x00, 0x00, 0x00,
        0x0A, 0x49, 0x44, 0x41, 0x54, 0x78, 0x9C, 0x63, 0x00, 0x01, 0x00, 0x00,
        0x05, 0x00, 0x01, 0x0D, 0x0A, 0x2D, 0xB4, 0x00, 0x00, 0x00, 0x00, 0x49,
        0x45, 0x4E, 0x44, 0xAE, 0x42, 0x60, 0x82,
      ]);

      // Simulate user selecting an image
      state.setSelectedImageForTesting(dummyBytes, 'amlodipine_strip.jpg');
      await tester.pump();

      // Preview banner should now be visible
      expect(find.byKey(const Key('image_preview_banner')), findsOneWidget);
      expect(find.text('മരുന്നിന്റെ ഫോട്ടോ തിരഞ്ഞെടുത്തു'), findsOneWidget);
      expect(find.text('amlodipine_strip.jpg'), findsOneWidget);

      // Verify Retake, Replace, and Cancel buttons exist
      expect(find.byKey(const Key('retake_button')), findsOneWidget);
      expect(find.byKey(const Key('replace_button')), findsOneWidget);
      expect(find.byKey(const Key('cancel_image_button')), findsOneWidget);

      // Tapping Cancel clears the preview
      await tester.tap(find.byKey(const Key('cancel_image_button')));
      await tester.pump();

      expect(find.byKey(const Key('image_preview_banner')), findsNothing);
      expect(state.selectedImageBytesForTesting, isNull);
    });
  });
}
