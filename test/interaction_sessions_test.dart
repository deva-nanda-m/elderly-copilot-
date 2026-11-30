import 'dart:convert';
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:elderly_conv_copilot/services/local_storage_service.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late String testDbPath;

  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    final tempDir = await Directory.systemTemp.createTemp('eldercare_sess_test_');
    testDbPath = '${tempDir.path}${Platform.pathSeparator}test_sessions.db';
    await LocalStorageService.closeDatabase();
    await LocalStorageService.getDatabase(customPath: testDbPath);
  });

  tearDown(() async {
    await LocalStorageService.closeDatabase();
    try {
      final file = File(testDbPath);
      if (await file.exists()) {
        await file.delete();
      }
    } catch (_) {}
  });

  group('Session-Level Interaction Tracking Tests', () {
    test('1. Multiple messages in a session maintain exactly one session record and compute duration on end', () async {
      const elderId = 'elder_sess_01';
      const sessionId = 'session_001';
      final t0 = DateTime.utc(2026, 11, 29, 8, 0, 0);

      await LocalStorageService.startInteractionSession(
        elderId: elderId,
        sessionId: sessionId,
        startTime: t0,
        interactionType: 'user_initiated',
        interactionSource: 'voice',
      );

      await LocalStorageService.saveChatMessage(
        id: 'u1',
        elderId: elderId,
        sessionId: sessionId,
        role: 'user',
        text: 'ഹലോ',
        timestamp: t0,
        metadata: {'interaction_type': 'user_initiated', 'interaction_source': 'voice'},
        syncStatus: 'pending',
      );

      // Duplicate save of same message ID must not double-count
      await LocalStorageService.saveChatMessage(
        id: 'u1',
        elderId: elderId,
        sessionId: sessionId,
        role: 'user',
        text: 'ഹലോ',
        timestamp: t0,
        metadata: {'interaction_type': 'user_initiated', 'interaction_source': 'voice'},
        syncStatus: 'pending',
      );

      await LocalStorageService.saveChatMessage(
        id: 'a1',
        elderId: elderId,
        sessionId: sessionId,
        role: 'assistant',
        text: 'നമസ്കാരം അപ്പൂപ്പാ!',
        timestamp: t0.add(const Duration(seconds: 5)),
        metadata: {'interaction_type': 'user_initiated', 'interaction_source': 'voice'},
        syncStatus: 'synced',
      );

      await LocalStorageService.endInteractionSession(
        elderId: elderId,
        sessionId: sessionId,
        status: 'completed',
        endTime: t0.add(const Duration(minutes: 2)),
      );

      final sessions = await LocalStorageService.getInteractionSessions(elderId: elderId);
      expect(sessions.length, equals(1));
      final s = sessions.first;
      expect(s['session_id'], equals(sessionId));
      expect(s['message_count'], equals(2));
      expect(s['user_message_count'], equals(1));
      expect(s['assistant_message_count'], equals(1));
      expect(s['interaction_type'], equals('user_initiated'));
      expect(s['interaction_source'], equals('voice'));
      expect(s['status'], equals('completed'));
      expect(s['duration'], equals(120.0));
    });

    test('2. Unexpected app closure marks previous active sessions as interrupted and queues sync', () async {
      const elderId = 'elder_crash_01';
      const crashedSession = 'session_crashed';
      const newSession = 'session_new';
      final t0 = DateTime.utc(2026, 11, 29, 9, 0, 0);

      await LocalStorageService.startInteractionSession(
        elderId: elderId,
        sessionId: crashedSession,
        startTime: t0,
        interactionType: 'user_initiated',
        interactionSource: 'text',
      );
      await LocalStorageService.saveChatMessage(
        id: 'crash_u1',
        elderId: elderId,
        sessionId: crashedSession,
        role: 'user',
        text: 'എനിക്ക് മരുന്ന് വേണം',
        timestamp: t0.add(const Duration(seconds: 45)),
        metadata: {'interaction_type': 'user_initiated', 'interaction_source': 'text'},
        syncStatus: 'synced',
      );

      // Simulate restart with a new sessionId
      final recovered = await LocalStorageService.recoverUnclosedSessions(
        elderId: elderId,
        currentSessionId: newSession,
      );
      expect(recovered, equals(1));

      final sessions = await LocalStorageService.getInteractionSessions(elderId: elderId);
      expect(sessions.length, equals(1));
      expect(sessions.first['status'], equals('interrupted'));
      expect(sessions.first['duration'], equals(45.0));

      // Verify end_session operation is queued for duplicate-safe backend sync
      final pending = await LocalStorageService.getPendingSyncOperations(elderId);
      expect(pending.any((op) => op['action'] == 'end_session' && op['entity_id'] == crashedSession), isTrue);

      final mockClient = MockClient((request) async {
        final body = jsonDecode(request.body);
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

      final syncRes = await LocalStorageService.syncPendingQueue(
        elderId: elderId,
        token: 'tok',
        baseUrl: 'http://127.0.0.1:8000',
        httpClient: mockClient,
      );
      expect(syncRes['status'], equals('success'));

      final afterSync = await LocalStorageService.getInteractionSessions(elderId: elderId);
      expect(afterSync.first['sync_status'], equals('synced'));
    });
  });
}

