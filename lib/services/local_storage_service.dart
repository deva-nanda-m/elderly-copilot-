import 'dart:convert';
import 'dart:io' show Platform;
import 'package:flutter/foundation.dart' show kIsWeb, debugPrint;
import 'package:http/http.dart' as http;
import 'package:path/path.dart' as p;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite/sqflite.dart' as sqflite;
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

/// Multiplatform local storage and SQLite repository for ElderCare Copilot.
/// Provides:
/// - Resilient SQLite persistence for all finalized user messages and Gemini responses
/// - Association with elder_id, session_id, message ID, role, and timestamp
/// - Pagination support for loading earlier conversation turns
/// - Duplicate-safe offline sync queue uploading to central database
/// - Secure session storage and elder account isolation
class LocalStorageService {
  static const String _keyToken = 'auth_token';
  static const String _keyElderId = 'elder_id';
  static const String _keyElderName = 'elder_name';
  static const String _keyCaregiverCode = 'caregiver_linking_code';
  static const String _keyLanguage = 'preferred_language';
  static const String _keyGender = 'gender';
  static const String _keyDob = 'date_of_birth';
  static const String _keyAge = 'age';
  static const String _keyPhone = 'phone_number';
  static const String _keyAddress = 'address';
  static const String _keyEmergencyContact = 'emergency_contact';
  static const String _keyCaregiverName = 'caregiver_name';
  static const String _keyCaregiverRelationship = 'caregiver_relationship';
  static const String _keyCaregiverPhone = 'caregiver_phone';
  static const String _keyCaregiverEmail = 'caregiver_email';
  static const String _keyOfflineMessagesPrefix = 'offline_messages_';
  static const String _keyOfflineMedsPrefix = 'offline_meds_';
  static const String _keySyncQueue = 'pending_sync_queue';

  // Fast in-memory cache to guarantee zero-failure session operations
  static final Map<String, String> _memoryStore = {};

  // SQLite database singleton instance
  static sqflite.Database? _database;
  static bool _ffiInitialized = false;

  // ---------------------------------------------------------------------------
  // SQLITE DATABASE INITIALIZATION & ACCESS
  // ---------------------------------------------------------------------------

  /// Initializes the platform database factory (FFI for Desktop/Tests, native for Android/iOS)
  static void _ensureFfiInitialized() {
    if (_ffiInitialized) return;
    if (!kIsWeb) {
      if (Platform.isWindows || Platform.isLinux || Platform.isMacOS) {
        sqfliteFfiInit();
        sqflite.databaseFactory = databaseFactoryFfi;
      }
    }
    _ffiInitialized = true;
  }

  static String? customDatabasePath;

  /// Returns the local SQLite database instance, creating tables and indexes if needed
  static Future<sqflite.Database> getDatabase({String? customPath}) async {
    if (_database != null && _database!.isOpen) {
      return _database!;
    }

    _ensureFfiInitialized();

    if (customPath != null) {
      customDatabasePath = customPath;
    }

    String dbPath;
    if (customDatabasePath != null) {
      dbPath = customDatabasePath!;
    } else if (kIsWeb) {
      // In-memory or fallback path for web
      dbPath = 'eldercare_local.db';
    } else {
      final databasesDir = await sqflite.getDatabasesPath();
      dbPath = p.join(databasesDir, 'eldercare_local.db');
    }

    _database = await sqflite.openDatabase(
      dbPath,
      version: 1,
      onCreate: (db, version) async {
        // Chat messages table matching the central DB schema
        await db.execute('''
          CREATE TABLE IF NOT EXISTS chat_messages (
            id TEXT PRIMARY KEY,
            elder_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            text TEXT NOT NULL,
            audio_url TEXT,
            timestamp TEXT NOT NULL,
            metadata_json TEXT,
            sync_status TEXT NOT NULL DEFAULT 'pending'
          );
        ''');

        await db.execute('''
          CREATE INDEX IF NOT EXISTS idx_chat_messages_elder_time 
          ON chat_messages(elder_id, timestamp);
        ''');

        await db.execute('''
          CREATE INDEX IF NOT EXISTS idx_chat_messages_session 
          ON chat_messages(elder_id, session_id);
        ''');

        // Sync queue table for resilient offline synchronization
        await db.execute('''
          CREATE TABLE IF NOT EXISTS sync_queue (
            operation_id TEXT PRIMARY KEY,
            elder_id TEXT NOT NULL,
            action TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            data_json TEXT NOT NULL,
            client_timestamp TEXT NOT NULL,
            retry_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending'
          );
        ''');

        await db.execute('''
          CREATE INDEX IF NOT EXISTS idx_sync_queue_elder_status 
          ON sync_queue(elder_id, status);
        ''');

        // Medications table for offline proactive reminders
        await db.execute('''
          CREATE TABLE IF NOT EXISTS medications (
            id TEXT PRIMARY KEY,
            elder_id TEXT NOT NULL,
            name TEXT NOT NULL,
            dosage TEXT NOT NULL,
            schedules_json TEXT NOT NULL,
            instructions TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            prescribed_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
          );
        ''');

        await db.execute('''
          CREATE INDEX IF NOT EXISTS idx_medications_elder_active 
          ON medications(elder_id, is_active);
        ''');

        // Medication adherence logs table
        await db.execute('''
          CREATE TABLE IF NOT EXISTS medication_logs (
            id TEXT PRIMARY KEY,
            elder_id TEXT NOT NULL,
            medicine_id TEXT NOT NULL,
            medicine_name TEXT NOT NULL,
            scheduled_time TEXT NOT NULL,
            taken_status TEXT NOT NULL,
            taken_at TEXT,
            notes TEXT,
            timestamp TEXT NOT NULL,
            sync_status TEXT NOT NULL DEFAULT 'pending'
          );
        ''');

        await db.execute('''
          CREATE INDEX IF NOT EXISTS idx_medication_logs_elder_time 
          ON medication_logs(elder_id, scheduled_time);
        ''');

        // Elder profiles table for offline access and local edits
        await db.execute('''
          CREATE TABLE IF NOT EXISTS elder_profiles (
            elder_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            login_identifier TEXT,
            gender TEXT,
            date_of_birth TEXT,
            age INTEGER,
            phone_number TEXT,
            preferred_language TEXT,
            address TEXT,
            emergency_contact TEXT,
            caregiver_name TEXT,
            caregiver_relationship TEXT,
            caregiver_phone TEXT,
            caregiver_email TEXT,
            caregiver_linking_code TEXT,
            updated_at TEXT,
            sync_status TEXT NOT NULL DEFAULT 'synced'
          );
        ''');

        // Emergency alerts table for local offline resilience
        await db.execute('''
          CREATE TABLE IF NOT EXISTS emergency_alerts (
            id TEXT PRIMARY KEY,
            elder_id TEXT NOT NULL,
            elder_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            timestamp TEXT NOT NULL,
            location_latitude REAL,
            location_longitude REAL,
            location_address TEXT,
            location_accuracy REAL,
            emergency_contact TEXT,
            caregiver_name TEXT,
            caregiver_phone TEXT,
            notes TEXT,
            sync_status TEXT NOT NULL DEFAULT 'pending',
            synced_at TEXT
          );
        ''');
        await db.execute('''
          CREATE INDEX IF NOT EXISTS idx_emergency_alerts_elder_sync 
          ON emergency_alerts(elder_id, sync_status);
        ''');

        // Medication reminder history table for proactive delivery and adherence tracking
        await db.execute('''
          CREATE TABLE IF NOT EXISTS medication_reminder_history (
            reminder_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            medication_id TEXT NOT NULL,
            medicine_name TEXT NOT NULL,
            dosage TEXT NOT NULL,
            scheduled_datetime TEXT NOT NULL,
            notification_delivered_at TEXT,
            acknowledged_at TEXT,
            reminder_message TEXT NOT NULL,
            delivery_status TEXT NOT NULL DEFAULT 'pending',
            adherence_status TEXT NOT NULL DEFAULT 'not_acknowledged',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            sync_status TEXT NOT NULL DEFAULT 'pending'
          );
        ''');

        await db.execute('''
          CREATE INDEX IF NOT EXISTS idx_rem_hist_user_time 
          ON medication_reminder_history(user_id, scheduled_datetime);
        ''');
      },
    );

    // Ensure all tables exist if database was previously created on version 1
    if (!kIsWeb) {
      await _database!.execute('''
        CREATE TABLE IF NOT EXISTS elder_profiles (
          elder_id TEXT PRIMARY KEY,
          name TEXT NOT NULL,
          login_identifier TEXT,
          gender TEXT,
          date_of_birth TEXT,
          age INTEGER,
          phone_number TEXT,
          preferred_language TEXT,
          address TEXT,
          emergency_contact TEXT,
          caregiver_name TEXT,
          caregiver_relationship TEXT,
          caregiver_phone TEXT,
          caregiver_email TEXT,
          caregiver_linking_code TEXT,
          updated_at TEXT,
          sync_status TEXT NOT NULL DEFAULT 'synced'
        );
      ''');
      await _database!.execute('''
        CREATE TABLE IF NOT EXISTS medications (
          id TEXT PRIMARY KEY,
          elder_id TEXT NOT NULL,
          name TEXT NOT NULL,
          dosage TEXT NOT NULL,
          schedules_json TEXT NOT NULL,
          instructions TEXT,
          is_active INTEGER NOT NULL DEFAULT 1,
          prescribed_by TEXT,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
      ''');
      await _database!.execute('''
        CREATE INDEX IF NOT EXISTS idx_medications_elder_active 
        ON medications(elder_id, is_active);
      ''');
      await _database!.execute('''
        CREATE TABLE IF NOT EXISTS medication_logs (
          id TEXT PRIMARY KEY,
          elder_id TEXT NOT NULL,
          medicine_id TEXT NOT NULL,
          medicine_name TEXT NOT NULL,
          scheduled_time TEXT NOT NULL,
          taken_status TEXT NOT NULL,
          taken_at TEXT,
          notes TEXT,
          timestamp TEXT NOT NULL,
          sync_status TEXT NOT NULL DEFAULT 'pending'
        );
      ''');
      await _database!.execute('''
        CREATE INDEX IF NOT EXISTS idx_medication_logs_elder_time 
        ON medication_logs(elder_id, scheduled_time);
      ''');
      await _database!.execute('''
        CREATE TABLE IF NOT EXISTS emergency_alerts (
          id TEXT PRIMARY KEY,
          elder_id TEXT NOT NULL,
          elder_name TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'active',
          timestamp TEXT NOT NULL,
          location_latitude REAL,
          location_longitude REAL,
          location_address TEXT,
          location_accuracy REAL,
          emergency_contact TEXT,
          caregiver_name TEXT,
          caregiver_phone TEXT,
          notes TEXT,
          sync_status TEXT NOT NULL DEFAULT 'pending',
          synced_at TEXT
        );
      ''');
      await _database!.execute('''
        CREATE INDEX IF NOT EXISTS idx_emergency_alerts_elder_sync 
        ON emergency_alerts(elder_id, sync_status);
      ''');

      await _database!.execute('''
        CREATE TABLE IF NOT EXISTS medication_reminder_history (
          reminder_id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          medication_id TEXT NOT NULL,
          medicine_name TEXT NOT NULL,
          dosage TEXT NOT NULL,
          scheduled_datetime TEXT NOT NULL,
          notification_delivered_at TEXT,
          acknowledged_at TEXT,
          reminder_message TEXT NOT NULL,
          delivery_status TEXT NOT NULL DEFAULT 'pending',
          adherence_status TEXT NOT NULL DEFAULT 'not_acknowledged',
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          sync_status TEXT NOT NULL DEFAULT 'pending'
        );
      ''');

      await _database!.execute('''
        CREATE INDEX IF NOT EXISTS idx_rem_hist_user_time 
        ON medication_reminder_history(user_id, scheduled_datetime);
      ''');
    }

    return _database!;
  }

  /// Closes database instance (useful during tests or logout)
  static Future<void> closeDatabase() async {
    if (_database != null && _database!.isOpen) {
      await _database!.close();
      _database = null;
    }
  }

  // ---------------------------------------------------------------------------
  // AUTH SESSION MANAGEMENT
  // ---------------------------------------------------------------------------

  /// Persists active elder session so repeated logins are unnecessary
  static Future<void> saveSession({
    required String token,
    required String elderId,
    required String name,
    required String caregiverLinkingCode,
    String preferredLanguage = 'ml',
    String? gender,
    String? dateOfBirth,
    int? age,
    String? phoneNumber,
    String? address,
    String? emergencyContact,
    String? caregiverName,
    String? caregiverRelationship,
    String? caregiverPhone,
    String? caregiverEmail,
  }) async {
    _memoryStore[_keyToken] = token;
    _memoryStore[_keyElderId] = elderId;
    _memoryStore[_keyElderName] = name;
    _memoryStore[_keyCaregiverCode] = caregiverLinkingCode;
    _memoryStore[_keyLanguage] = preferredLanguage;
    if (gender != null) _memoryStore[_keyGender] = gender;
    if (dateOfBirth != null) _memoryStore[_keyDob] = dateOfBirth;
    if (age != null) _memoryStore[_keyAge] = age.toString();
    if (phoneNumber != null) _memoryStore[_keyPhone] = phoneNumber;
    if (address != null) _memoryStore[_keyAddress] = address;
    if (emergencyContact != null) _memoryStore[_keyEmergencyContact] = emergencyContact;
    if (caregiverName != null) _memoryStore[_keyCaregiverName] = caregiverName;
    if (caregiverRelationship != null) _memoryStore[_keyCaregiverRelationship] = caregiverRelationship;
    if (caregiverPhone != null) _memoryStore[_keyCaregiverPhone] = caregiverPhone;
    if (caregiverEmail != null) _memoryStore[_keyCaregiverEmail] = caregiverEmail;

    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_keyToken, token);
      await prefs.setString(_keyElderId, elderId);
      await prefs.setString(_keyElderName, name);
      await prefs.setString(_keyCaregiverCode, caregiverLinkingCode);
      await prefs.setString(_keyLanguage, preferredLanguage);
      if (gender != null) await prefs.setString(_keyGender, gender);
      if (dateOfBirth != null) await prefs.setString(_keyDob, dateOfBirth);
      if (age != null) await prefs.setInt(_keyAge, age);
      if (phoneNumber != null) await prefs.setString(_keyPhone, phoneNumber);
      if (address != null) await prefs.setString(_keyAddress, address);
      if (emergencyContact != null) await prefs.setString(_keyEmergencyContact, emergencyContact);
      if (caregiverName != null) await prefs.setString(_keyCaregiverName, caregiverName);
      if (caregiverRelationship != null) await prefs.setString(_keyCaregiverRelationship, caregiverRelationship);
      if (caregiverPhone != null) await prefs.setString(_keyCaregiverPhone, caregiverPhone);
      if (caregiverEmail != null) await prefs.setString(_keyCaregiverEmail, caregiverEmail);
    } catch (_) {}

    // Also persist into SQLite elder_profiles table if on native
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.insert(
          'elder_profiles',
          {
            'elder_id': elderId,
            'name': name,
            'gender': gender,
            'date_of_birth': dateOfBirth,
            'age': age,
            'phone_number': phoneNumber,
            'preferred_language': preferredLanguage,
            'address': address,
            'emergency_contact': emergencyContact,
            'caregiver_name': caregiverName,
            'caregiver_relationship': caregiverRelationship,
            'caregiver_phone': caregiverPhone,
            'caregiver_email': caregiverEmail,
            'caregiver_linking_code': caregiverLinkingCode,
            'updated_at': DateTime.now().toUtc().toIso8601String(),
            'sync_status': 'synced',
          },
          conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
        );
      } catch (_) {}
    }
  }

  /// Restores active session if valid token exists
  static Future<Map<String, String>?> getActiveSession() async {
    String? token = _memoryStore[_keyToken];
    String? elderId = _memoryStore[_keyElderId];
    String? name = _memoryStore[_keyElderName];
    String? caregiverCode = _memoryStore[_keyCaregiverCode];
    String? language = _memoryStore[_keyLanguage];
    String? gender = _memoryStore[_keyGender];
    String? dateOfBirth = _memoryStore[_keyDob];
    String? age = _memoryStore[_keyAge];
    String? phoneNumber = _memoryStore[_keyPhone];
    String? address = _memoryStore[_keyAddress];
    String? emergencyContact = _memoryStore[_keyEmergencyContact];
    String? caregiverName = _memoryStore[_keyCaregiverName];
    String? caregiverRelationship = _memoryStore[_keyCaregiverRelationship];
    String? caregiverPhone = _memoryStore[_keyCaregiverPhone];
    String? caregiverEmail = _memoryStore[_keyCaregiverEmail];

    try {
      final prefs = await SharedPreferences.getInstance();
      token = prefs.getString(_keyToken) ?? token;
      elderId = prefs.getString(_keyElderId) ?? elderId;
      name = prefs.getString(_keyElderName) ?? name;
      caregiverCode = prefs.getString(_keyCaregiverCode) ?? caregiverCode;
      language = prefs.getString(_keyLanguage) ?? language;
      gender = prefs.getString(_keyGender) ?? gender;
      dateOfBirth = prefs.getString(_keyDob) ?? dateOfBirth;
      if (prefs.getInt(_keyAge) != null) {
        age = prefs.getInt(_keyAge)!.toString();
      } else {
        age = prefs.getString(_keyAge) ?? age;
      }
      phoneNumber = prefs.getString(_keyPhone) ?? phoneNumber;
      address = prefs.getString(_keyAddress) ?? address;
      emergencyContact = prefs.getString(_keyEmergencyContact) ?? emergencyContact;
      caregiverName = prefs.getString(_keyCaregiverName) ?? caregiverName;
      caregiverRelationship = prefs.getString(_keyCaregiverRelationship) ?? caregiverRelationship;
      caregiverPhone = prefs.getString(_keyCaregiverPhone) ?? caregiverPhone;
      caregiverEmail = prefs.getString(_keyCaregiverEmail) ?? caregiverEmail;
    } catch (_) {}

    if (token == null || elderId == null || token.isEmpty || elderId.isEmpty) {
      return null;
    }

    // Try reading profile row from SQLite if available to guarantee freshest offline edits
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        final rows = await db.query(
          'elder_profiles',
          where: 'elder_id = ?',
          whereArgs: [elderId],
          limit: 1,
        );
        if (rows.isNotEmpty) {
          final row = rows.first;
          name = row['name']?.toString() ?? name;
          gender = row['gender']?.toString() ?? gender;
          dateOfBirth = row['date_of_birth']?.toString() ?? dateOfBirth;
          age = row['age']?.toString() ?? age;
          phoneNumber = row['phone_number']?.toString() ?? phoneNumber;
          language = row['preferred_language']?.toString() ?? language;
          address = row['address']?.toString() ?? address;
          emergencyContact = row['emergency_contact']?.toString() ?? emergencyContact;
          caregiverName = row['caregiver_name']?.toString() ?? caregiverName;
          caregiverRelationship = row['caregiver_relationship']?.toString() ?? caregiverRelationship;
          caregiverPhone = row['caregiver_phone']?.toString() ?? caregiverPhone;
          caregiverEmail = row['caregiver_email']?.toString() ?? caregiverEmail;
          caregiverCode = row['caregiver_linking_code']?.toString() ?? caregiverCode;
        }
      } catch (_) {}
    }

    final result = <String, String>{
      'token': token,
      'elder_id': elderId,
      'name': name ?? 'അപ്പൂപ്പൻ / അമ്മൂമ്മ',
      'caregiver_linking_code': caregiverCode ?? '',
      'preferred_language': language ?? 'ml',
    };
    if (gender != null && gender.isNotEmpty) result['gender'] = gender;
    if (dateOfBirth != null && dateOfBirth.isNotEmpty) result['date_of_birth'] = dateOfBirth;
    if (age != null && age.isNotEmpty) result['age'] = age;
    if (phoneNumber != null && phoneNumber.isNotEmpty) result['phone_number'] = phoneNumber;
    if (address != null && address.isNotEmpty) result['address'] = address;
    if (emergencyContact != null && emergencyContact.isNotEmpty) result['emergency_contact'] = emergencyContact;
    if (caregiverName != null && caregiverName.isNotEmpty) result['caregiver_name'] = caregiverName;
    if (caregiverRelationship != null && caregiverRelationship.isNotEmpty) result['caregiver_relationship'] = caregiverRelationship;
    if (caregiverPhone != null && caregiverPhone.isNotEmpty) result['caregiver_phone'] = caregiverPhone;
    if (caregiverEmail != null && caregiverEmail.isNotEmpty) result['caregiver_email'] = caregiverEmail;

    return result;
  }

  /// Convenience getter for active authentication bearer token
  static Future<String?> getAuthToken() async {
    final session = await getActiveSession();
    return session?['token'];
  }

  /// Clears active session on logout
  static Future<void> clearSession() async {
    _memoryStore.clear();

    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove(_keyToken);
      await prefs.remove(_keyElderId);
      await prefs.remove(_keyElderName);
      await prefs.remove(_keyCaregiverCode);
      await prefs.remove(_keyLanguage);
      await prefs.remove(_keyGender);
      await prefs.remove(_keyDob);
      await prefs.remove(_keyAge);
      await prefs.remove(_keyPhone);
      await prefs.remove(_keyAddress);
      await prefs.remove(_keyEmergencyContact);
      await prefs.remove(_keyCaregiverName);
      await prefs.remove(_keyCaregiverRelationship);
      await prefs.remove(_keyCaregiverPhone);
      await prefs.remove(_keyCaregiverEmail);
      await prefs.clear();
    } catch (_) {}
  }

  // ---------------------------------------------------------------------------
  // SQLITE CHAT PERSISTENCE (STEP 3)
  // ---------------------------------------------------------------------------

  /// Saves a finalized user message or Gemini response to local SQLite.
  /// Automatically queues unsynced user messages for central DB synchronization.
  static Future<void> saveChatMessage({
    required String id,
    required String elderId,
    required String sessionId,
    required String role,
    required String text,
    String? audioUrl,
    required DateTime timestamp,
    String syncStatus = 'pending',
    Map<String, dynamic>? metadata,
  }) async {
    if (kIsWeb) {
      await _fallbackSaveMessage(
        id: id,
        elderId: elderId,
        sessionId: sessionId,
        role: role,
        text: text,
        audioUrl: audioUrl,
        timestamp: timestamp,
        syncStatus: syncStatus,
      );
      return;
    }

    try {
      final db = await getDatabase();
      final isoTimestamp = timestamp.toUtc().toIso8601String();
      final metaJson = jsonEncode(metadata ?? {});

      await db.insert(
        'chat_messages',
        {
          'id': id,
          'elder_id': elderId,
          'session_id': sessionId,
          'role': role,
          'text': text,
          'audio_url': audioUrl,
          'timestamp': isoTimestamp,
          'metadata_json': metaJson,
          'sync_status': syncStatus,
        },
        conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
      );

      // If message is pending sync, queue operation idempotently
      if (syncStatus == 'pending') {
        final opId = 'op_$id';
        await db.insert(
          'sync_queue',
          {
            'operation_id': opId,
            'elder_id': elderId,
            'action': 'insert_message',
            'entity_id': id,
            'data_json': jsonEncode({
              'session_id': sessionId,
              'role': role,
              'text': text,
              'audio_url': audioUrl,
              'metadata': metadata ?? {},
            }),
            'client_timestamp': isoTimestamp,
            'retry_count': 0,
            'status': 'pending',
          },
          conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
        );
      }
    } catch (e) {
      // Robust fallback to SharedPreferences if SQLite fails or on web
      debugPrint('SQLite saveChatMessage fallback: $e');
      await _fallbackSaveMessage(
        id: id,
        elderId: elderId,
        sessionId: sessionId,
        role: role,
        text: text,
        audioUrl: audioUrl,
        timestamp: timestamp,
        syncStatus: syncStatus,
      );
    }
  }

  /// Marks a specific message as synced in SQLite and removes from the sync queue
  static Future<void> markMessageSynced(String messageId) async {
    if (kIsWeb) {
      await _fallbackMarkSynced(messageId);
      return;
    }

    try {
      final db = await getDatabase();
      await db.update(
        'chat_messages',
        {'sync_status': 'synced'},
        where: 'id = ?',
        whereArgs: [messageId],
      );
      await db.delete(
        'sync_queue',
        where: 'entity_id = ? OR operation_id = ?',
        whereArgs: [messageId, 'op_$messageId'],
      );
    } catch (e) {
      debugPrint('SQLite markMessageSynced fallback: $e');
    }
  }

  /// Restores chat history for an authenticated elder from SQLite.
  /// Strictly isolates records by elderId and orders chronologically (oldest to newest).
  static Future<List<Map<String, dynamic>>> getChatHistory({
    required String elderId,
    String? sessionId,
    int limit = 30,
    int offset = 0,
  }) async {
    if (kIsWeb) {
      return _fallbackGetHistory(elderId);
    }

    try {
      final db = await getDatabase();
      String whereClause = 'elder_id = ?';
      List<dynamic> whereArgs = [elderId];

      if (sessionId != null) {
        whereClause += ' AND session_id = ?';
        whereArgs.add(sessionId);
      }

      final rows = await db.query(
        'chat_messages',
        where: whereClause,
        whereArgs: whereArgs,
        orderBy: 'timestamp DESC',
        limit: limit,
        offset: offset,
      );

      // Return in chronological order for UI display
      final results = rows.map((r) => Map<String, dynamic>.from(r)).toList();
      return results.reversed.toList();
    } catch (e) {
      debugPrint('SQLite getChatHistory fallback: $e');
      return _fallbackGetHistory(elderId);
    }
  }

  /// Loads earlier chat messages before a given timestamp for lazy loading / pagination
  static Future<List<Map<String, dynamic>>> getEarlierMessages({
    required String elderId,
    String? sessionId,
    required DateTime beforeTimestamp,
    int limit = 20,
  }) async {
    try {
      final db = await getDatabase();
      final beforeIso = beforeTimestamp.toUtc().toIso8601String();

      String whereClause = 'elder_id = ? AND timestamp < ?';
      List<dynamic> whereArgs = [elderId, beforeIso];

      if (sessionId != null) {
        whereClause += ' AND session_id = ?';
        whereArgs.add(sessionId);
      }

      final rows = await db.query(
        'chat_messages',
        where: whereClause,
        whereArgs: whereArgs,
        orderBy: 'timestamp DESC',
        limit: limit,
      );

      final results = rows.map((r) => Map<String, dynamic>.from(r)).toList();
      return results.reversed.toList();
    } catch (e) {
      debugPrint('SQLite getEarlierMessages fallback: $e');
      return [];
    }
  }

  /// Returns conversational context turns strictly for the current session and elder.
  /// Never mixes sessions or different elders.
  static Future<List<Map<String, String>>> getContextTurns({
    required String elderId,
    required String sessionId,
    int maxTurns = 20,
  }) async {
    try {
      final db = await getDatabase();
      final rows = await db.query(
        'chat_messages',
        where: 'elder_id = ? AND session_id = ?',
        whereArgs: [elderId, sessionId],
        orderBy: 'timestamp DESC',
        limit: maxTurns,
      );

      final reversedRows = rows.reversed.toList();
      return reversedRows.map((r) {
        final role = r['role'] == 'user' ? 'user' : 'model';
        return {
          'role': role,
          'text': (r['text'] ?? '').toString(),
        };
      }).toList();
    } catch (_) {
      return [];
    }
  }

  /// Clears chat history for an elder (e.g. on account deletion or local reset)
  static Future<void> clearElderChat(String elderId) async {
    try {
      final db = await getDatabase();
      await db.delete('chat_messages', where: 'elder_id = ?', whereArgs: [elderId]);
      await db.delete('sync_queue', where: 'elder_id = ?', whereArgs: [elderId]);
    } catch (_) {}

    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove('$_keyOfflineMessagesPrefix$elderId');
    } catch (_) {}
  }

  // ---------------------------------------------------------------------------
  // DUPLICATE-SAFE SYNCHRONIZATION QUEUE (STEP 3)
  // ---------------------------------------------------------------------------

  /// Fetches pending synchronization operations for an elder
  static Future<List<Map<String, dynamic>>> getPendingSyncOperations(
    String elderId,
  ) async {
    try {
      final db = await getDatabase();
      final rows = await db.query(
        'sync_queue',
        where: 'elder_id = ? AND status = ?',
        whereArgs: [elderId, 'pending'],
        orderBy: 'client_timestamp ASC',
      );

      return rows.map((r) {
        final map = Map<String, dynamic>.from(r);
        try {
          map['data'] = jsonDecode(r['data_json'] as String);
        } catch (_) {
          map['data'] = {};
        }
        return map;
      }).toList();
    } catch (_) {
      return getPendingSyncQueue();
    }
  }

  /// Idempotently synchronizes pending offline operations with central FastAPI backend
  static Future<Map<String, dynamic>> syncPendingQueue({
    required String elderId,
    required String token,
    required String baseUrl,
    http.Client? httpClient,
  }) async {
    final client = httpClient ?? http.Client();
    try {
      final pendingOps = await getPendingSyncOperations(elderId);
      if (pendingOps.isEmpty) {
        return {'status': 'noop', 'synced_count': 0};
      }

      // Format payload according to SyncBatchRequest schema
      final batchPayload = {
        'elder_id': elderId,
        'operations': pendingOps.map((op) => {
          'operation_id': op['operation_id'],
          'elder_id': elderId,
          'action': op['action'],
          'entity_id': op['entity_id'],
          'data': op['data'] ?? {},
          'client_timestamp': op['client_timestamp'],
          'status': 'pending',
        }).toList(),
      };

      final response = await client.post(
        Uri.parse('$baseUrl/api/sync'),
        headers: {
          'Content-Type': 'application/json',
          'Authorization': 'Bearer $token',
        },
        body: jsonEncode(batchPayload),
      );

      if (response.statusCode == 200) {
        final data = jsonDecode(utf8.decode(response.bodyBytes));
        final List<dynamic> syncedIds = data['synced_operations'] ?? [];

        // Update local database to reflect synced state
        final db = await getDatabase();
        for (final opId in syncedIds) {
          final idStr = opId.toString();
          // Remove operation from queue
          await db.delete('sync_queue', where: 'operation_id = ?', whereArgs: [idStr]);
          // Mark associated chat message or medication log as synced
          final entityId = idStr.startsWith('op_') ? idStr.substring(3) : idStr;
          await db.update(
            'chat_messages',
            {'sync_status': 'synced'},
            where: 'id = ?',
            whereArgs: [entityId],
          );
          await db.update(
            'medication_logs',
            {'sync_status': 'synced'},
            where: 'id = ?',
            whereArgs: [entityId],
          );
          await db.update(
            'elder_profiles',
            {'sync_status': 'synced'},
            where: 'elder_id = ?',
            whereArgs: [elderId],
          );
          await db.update(
            'medication_reminder_history',
            {'sync_status': 'synced'},
            where: 'reminder_id = ?',
            whereArgs: [entityId],
          );
        }

        // Also clean up SharedPreferences queue if applicable
        try {
          await removeSyncedOperations(syncedIds.map((e) => e.toString()).toList());
        } catch (_) {}

        return {
          'status': 'success',
          'synced_count': syncedIds.length,
          'synced_ids': syncedIds,
        };
      } else {
        return {
          'status': 'error',
          'status_code': response.statusCode,
          'message': 'Server rejected sync request',
        };
      }
    } catch (e) {
      // Safe offline catch: no crash, operations remain queued for next retry
      return {
        'status': 'network_offline',
        'error': e.toString(),
      };
    } finally {
      if (httpClient == null) {
        client.close();
      }
    }
  }

  // ---------------------------------------------------------------------------
  // FALLBACK IMPLEMENTATIONS (WEB / SHARED PREFERENCES)
  // ---------------------------------------------------------------------------

  static Future<void> _fallbackSaveMessage({
    required String id,
    required String elderId,
    required String sessionId,
    required String role,
    required String text,
    String? audioUrl,
    required DateTime timestamp,
    String syncStatus = 'pending',
  }) async {
    final current = await _fallbackGetHistory(elderId);
    current.add({
      'id': id,
      'elder_id': elderId,
      'session_id': sessionId,
      'role': role,
      'text': text,
      'audio_url': audioUrl,
      'timestamp': timestamp.toUtc().toIso8601String(),
      'sync_status': syncStatus,
    });
    final trimmed = current.length > 80 ? current.sublist(current.length - 80) : current;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('$_keyOfflineMessagesPrefix$elderId', jsonEncode(trimmed));

    if (syncStatus == 'pending') {
      await queueSyncOperation({
        'operation_id': 'op_$id',
        'elder_id': elderId,
        'action': 'insert_message',
        'entity_id': id,
        'data': {
          'session_id': sessionId,
          'role': role,
          'text': text,
          'audio_url': audioUrl,
        },
        'client_timestamp': timestamp.toUtc().toIso8601String(),
      });
    }
  }

  static Future<List<Map<String, dynamic>>> _fallbackGetHistory(String elderId) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString('$_keyOfflineMessagesPrefix$elderId');
      if (raw == null || raw.isEmpty) return [];
      final List<dynamic> decoded = jsonDecode(raw);
      return decoded.map((e) => Map<String, dynamic>.from(e)).toList();
    } catch (_) {
      return [];
    }
  }

  static Future<void> _fallbackMarkSynced(String messageId) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final keys = prefs.getKeys().where((k) => k.startsWith(_keyOfflineMessagesPrefix));
      for (final k in keys) {
        final raw = prefs.getString(k);
        if (raw != null && raw.isNotEmpty) {
          final List<dynamic> list = jsonDecode(raw);
          bool modified = false;
          for (final item in list) {
            if (item['id'] == messageId) {
              item['sync_status'] = 'synced';
              modified = true;
            }
          }
          if (modified) {
            await prefs.setString(k, jsonEncode(list));
          }
        }
      }
    } catch (_) {}
  }

  // ---------------------------------------------------------------------------
  // BACKWARDS COMPATIBILITY & MEDICINES CACHE
  // ---------------------------------------------------------------------------

  static Future<void> saveLocalChatHistory(
    String elderId,
    List<Map<String, dynamic>> messages,
  ) async {
    for (final m in messages) {
      await saveChatMessage(
        id: m['id'] ?? 'msg_${elderId}_${DateTime.now().millisecondsSinceEpoch}',
        elderId: elderId,
        sessionId: m['session_id'] ?? 'default_session',
        role: (m['is_user'] == true || m['role'] == 'user') ? 'user' : 'assistant',
        text: m['text'] ?? '',
        audioUrl: m['audio_url'],
        timestamp: m['timestamp'] != null
            ? DateTime.tryParse(m['timestamp']) ?? DateTime.now()
            : DateTime.now(),
        syncStatus: m['sync_status'] ?? 'synced',
      );
    }
  }

  static Future<List<Map<String, dynamic>>> getLocalChatHistory(
    String elderId,
  ) async {
    return getChatHistory(elderId: elderId, limit: 60);
  }

  // ---------------------------------------------------------------------------
  // MEDICATIONS PERSISTENCE & ADHERENCE LOGS (SQLITE)
  // ---------------------------------------------------------------------------

  /// Persists authorized medication schedules to local SQLite and cache
  static Future<void> saveMedications(
    String elderId,
    List<Map<String, dynamic>> medicines,
  ) async {
    // 1. SharedPreferences backup for web / offline redundancy
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(
        '$_keyOfflineMedsPrefix$elderId',
        jsonEncode(medicines),
      );
    } catch (_) {}

    if (kIsWeb) return;

    // 2. SQLite storage
    try {
      final db = await getDatabase();
      final batch = db.batch();
      for (final m in medicines) {
        final schedulesJson = m['schedules'] is String
            ? m['schedules']
            : jsonEncode(m['schedules'] ?? []);
        batch.insert(
          'medications',
          {
            'id': m['id'] ?? 'med_${elderId}_${DateTime.now().millisecondsSinceEpoch}',
            'elder_id': elderId,
            'name': m['name'] ?? '',
            'dosage': m['dosage'] ?? '',
            'schedules_json': schedulesJson,
            'instructions': m['instructions'],
            'is_active': (m['is_active'] == false || m['is_active'] == 0) ? 0 : 1,
            'prescribed_by': m['prescribed_by'] ?? 'Authorized Care Provider',
            'created_at': m['created_at'] ?? DateTime.now().toUtc().toIso8601String(),
            'updated_at': m['updated_at'] ?? DateTime.now().toUtc().toIso8601String(),
          },
          conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
        );
      }
      await batch.commit(noResult: true);
    } catch (e) {
      debugPrint('SQLite saveMedications fallback: $e');
    }
  }

  /// Retrieves active authorized medications for an elder
  static Future<List<Map<String, dynamic>>> getMedications(String elderId) async {
    if (kIsWeb) {
      return getLocalMedicines(elderId);
    }

    try {
      final db = await getDatabase();
      final rows = await db.query(
        'medications',
        where: 'elder_id = ? AND is_active = 1',
        whereArgs: [elderId],
        orderBy: 'created_at ASC',
      );

      if (rows.isNotEmpty) {
        return rows.map((r) {
          final map = Map<String, dynamic>.from(r);
          try {
            map['schedules'] = jsonDecode(r['schedules_json'] as String);
          } catch (_) {
            map['schedules'] = [];
          }
          map['is_active'] = r['is_active'] == 1;
          return map;
        }).toList();
      }
    } catch (e) {
      debugPrint('SQLite getMedications fallback: $e');
    }

    return getLocalMedicines(elderId);
  }

  /// Saves or updates a single medication
  static Future<void> saveSingleMedication(Map<String, dynamic> med) async {
    final elderId = med['elder_id']?.toString() ?? 'elder_default';
    final existing = await getMedications(elderId);
    final index = existing.indexWhere((m) => m['id'] == med['id']);
    if (index != -1) {
      existing[index] = med;
    } else {
      existing.add(med);
    }
    await saveMedications(elderId, existing);
  }

  /// Deactivates or removes a medication
  static Future<void> deleteMedication(String elderId, String medId) async {
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.update(
          'medications',
          {'is_active': 0, 'updated_at': DateTime.now().toUtc().toIso8601String()},
          where: 'id = ? AND elder_id = ?',
          whereArgs: [medId, elderId],
        );
      } catch (e) {
        debugPrint('deleteMedication SQLite error: $e');
      }
    }

    final existing = await getLocalMedicines(elderId);
    existing.removeWhere((m) => m['id'] == medId);
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('$_keyOfflineMedsPrefix$elderId', jsonEncode(existing));
  }

  /// Saves a medication adherence response (Taken, Remind Later, Not Taken) to SQLite
  /// and queues an idempotent sync operation for backend synchronization.
  static Future<void> saveMedicationLog({
    String? id,
    required String elderId,
    required String medicineId,
    required String medicineName,
    required String scheduledTime,
    required String takenStatus, // 'taken', 'snoozed', 'skipped'
    String? takenAt,
    String? notes,
    DateTime? timestamp,
    String syncStatus = 'pending',
  }) async {
    final now = timestamp ?? DateTime.now();
    final logId = id ?? 'log_${elderId}_${now.millisecondsSinceEpoch}';
    final isoNow = now.toUtc().toIso8601String();
    final takenAtStr = takenAt ?? isoNow;

    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.insert(
          'medication_logs',
          {
            'id': logId,
            'elder_id': elderId,
            'medicine_id': medicineId,
            'medicine_name': medicineName,
            'scheduled_time': scheduledTime,
            'taken_status': takenStatus,
            'taken_at': takenAtStr,
            'notes': notes,
            'timestamp': isoNow,
            'sync_status': syncStatus,
          },
          conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
        );

        if (syncStatus == 'pending') {
          final opId = 'op_$logId';
          await db.insert(
            'sync_queue',
            {
              'operation_id': opId,
              'elder_id': elderId,
              'action': 'log_medication',
              'entity_id': logId,
              'data_json': jsonEncode({
                'medicine_id': medicineId,
                'medicine_name': medicineName,
                'scheduled_time': scheduledTime,
                'taken_status': takenStatus,
                'taken_at': takenAtStr,
                'notes': notes,
                'timestamp': isoNow,
              }),
              'client_timestamp': isoNow,
              'retry_count': 0,
              'status': 'pending',
            },
            conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
          );
        }
        return;
      } catch (e) {
        debugPrint('SQLite saveMedicationLog error: $e');
      }
    }

    // SharedPreferences Fallback
    try {
      final prefs = await SharedPreferences.getInstance();
      final key = 'offline_med_logs_$elderId';
      final raw = prefs.getString(key);
      List<dynamic> logs = [];
      if (raw != null && raw.isNotEmpty) {
        try {
          logs = jsonDecode(raw);
        } catch (_) {}
      }
      logs.add({
        'id': logId,
        'elder_id': elderId,
        'medicine_id': medicineId,
        'medicine_name': medicineName,
        'scheduled_time': scheduledTime,
        'taken_status': takenStatus,
        'taken_at': takenAtStr,
        'notes': notes,
        'timestamp': isoNow,
        'sync_status': syncStatus,
      });
      await prefs.setString(key, jsonEncode(logs));

      if (syncStatus == 'pending') {
        await queueSyncOperation({
          'operation_id': 'op_$logId',
          'elder_id': elderId,
          'action': 'log_medication',
          'entity_id': logId,
          'data': {
            'medicine_id': medicineId,
            'medicine_name': medicineName,
            'scheduled_time': scheduledTime,
            'taken_status': takenStatus,
            'taken_at': takenAtStr,
            'notes': notes,
            'timestamp': isoNow,
          },
          'client_timestamp': isoNow,
        });
      }
    } catch (_) {}
  }

  /// Retrieves recorded medication adherence logs for an elder
  static Future<List<Map<String, dynamic>>> getMedicationLogs(
    String elderId, {
    int limit = 50,
  }) async {
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        final rows = await db.query(
          'medication_logs',
          where: 'elder_id = ?',
          whereArgs: [elderId],
          orderBy: 'timestamp DESC',
          limit: limit,
        );
        return rows.map((r) => Map<String, dynamic>.from(r)).toList();
      } catch (e) {
        debugPrint('SQLite getMedicationLogs fallback: $e');
      }
    }

    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString('offline_med_logs_$elderId');
      if (raw == null || raw.isEmpty) return [];
      final List<dynamic> list = jsonDecode(raw);
      return list.map((e) => Map<String, dynamic>.from(e)).toList().reversed.take(limit).toList();
    } catch (_) {
      return [];
    }
  }

  /// Marks a specific medication log as synced
  static Future<void> markMedicationLogSynced(String logId) async {
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.update(
          'medication_logs',
          {'sync_status': 'synced'},
          where: 'id = ?',
          whereArgs: [logId],
        );
        await db.delete(
          'sync_queue',
          where: 'entity_id = ? OR operation_id = ?',
          whereArgs: [logId, 'op_$logId'],
        );
        return;
      } catch (_) {}
    }

    try {
      final prefs = await SharedPreferences.getInstance();
      final keys = prefs.getKeys().where((k) => k.startsWith('offline_med_logs_'));
      for (final k in keys) {
        final raw = prefs.getString(k);
        if (raw != null) {
          final List<dynamic> list = jsonDecode(raw);
          for (final item in list) {
            if (item['id'] == logId) {
              item['sync_status'] = 'synced';
            }
          }
          await prefs.setString(k, jsonEncode(list));
        }
      }
    } catch (_) {}
  }

  // ---------------------------------------------------------------------------
  // MEDICATION REMINDER HISTORY PERSISTENCE (DELIVERY & ADHERENCE)
  // ---------------------------------------------------------------------------

  /// Persists a medication reminder instance (pending, delivered, or failed)
  static Future<void> saveReminderHistoryItem({
    required String reminderId,
    required String userId,
    required String medicationId,
    required String medicineName,
    required String dosage,
    required String scheduledDatetime,
    String? notificationDeliveredAt,
    String? acknowledgedAt,
    required String reminderMessage,
    String deliveryStatus = 'pending',
    String adherenceStatus = 'not_acknowledged',
    DateTime? createdAt,
    DateTime? updatedAt,
    String syncStatus = 'pending',
  }) async {
    final now = DateTime.now().toUtc().toIso8601String();
    final createdStr = createdAt?.toUtc().toIso8601String() ?? now;
    final updatedStr = updatedAt?.toUtc().toIso8601String() ?? now;

    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.insert(
          'medication_reminder_history',
          {
            'reminder_id': reminderId,
            'user_id': userId,
            'medication_id': medicationId,
            'medicine_name': medicineName,
            'dosage': dosage,
            'scheduled_datetime': scheduledDatetime,
            'notification_delivered_at': notificationDeliveredAt,
            'acknowledged_at': acknowledgedAt,
            'reminder_message': reminderMessage,
            'delivery_status': deliveryStatus,
            'adherence_status': adherenceStatus,
            'created_at': createdStr,
            'updated_at': updatedStr,
            'sync_status': syncStatus,
          },
          conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
        );

        if (syncStatus == 'pending') {
          final opId = 'op_rem_$reminderId';
          await db.insert(
            'sync_queue',
            {
              'operation_id': opId,
              'elder_id': userId,
              'action': 'log_reminder_history',
              'entity_id': reminderId,
              'data_json': jsonEncode({
                'reminder_id': reminderId,
                'user_id': userId,
                'medication_id': medicationId,
                'medicine_name': medicineName,
                'dosage': dosage,
                'scheduled_datetime': scheduledDatetime,
                'notification_delivered_at': notificationDeliveredAt,
                'acknowledged_at': acknowledgedAt,
                'reminder_message': reminderMessage,
                'delivery_status': deliveryStatus,
                'adherence_status': adherenceStatus,
                'created_at': createdStr,
                'updated_at': updatedStr,
              }),
              'client_timestamp': now,
              'retry_count': 0,
              'status': 'pending',
            },
            conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
          );
        }
        return;
      } catch (e) {
        debugPrint('SQLite saveReminderHistoryItem error: $e');
      }
    }

    // SharedPreferences fallback
    try {
      final prefs = await SharedPreferences.getInstance();
      final key = 'offline_rem_hist_$userId';
      final raw = prefs.getString(key);
      List<dynamic> list = [];
      if (raw != null && raw.isNotEmpty) {
        try { list = jsonDecode(raw); } catch (_) {}
      }
      final existingIdx = list.indexWhere((e) => e['reminder_id'] == reminderId);
      final itemMap = {
        'reminder_id': reminderId,
        'user_id': userId,
        'medication_id': medicationId,
        'medicine_name': medicineName,
        'dosage': dosage,
        'scheduled_datetime': scheduledDatetime,
        'notification_delivered_at': notificationDeliveredAt,
        'acknowledged_at': acknowledgedAt,
        'reminder_message': reminderMessage,
        'delivery_status': deliveryStatus,
        'adherence_status': adherenceStatus,
        'created_at': createdStr,
        'updated_at': updatedStr,
        'sync_status': syncStatus,
      };
      if (existingIdx != -1) {
        list[existingIdx] = itemMap;
      } else {
        list.add(itemMap);
      }
      await prefs.setString(key, jsonEncode(list));
    } catch (_) {}
  }

  /// Updates delivery status of a reminder (e.g. marked delivered upon TTS playback or notification trigger)
  static Future<void> updateReminderDeliveryStatus(
    String reminderId,
    String deliveryStatus, {
    DateTime? deliveredAt,
  }) async {
    final nowIso = (deliveredAt ?? DateTime.now()).toUtc().toIso8601String();
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.update(
          'medication_reminder_history',
          {
            'delivery_status': deliveryStatus,
            'notification_delivered_at': nowIso,
            'updated_at': nowIso,
          },
          where: 'reminder_id = ?',
          whereArgs: [reminderId],
        );
        return;
      } catch (e) {
        debugPrint('SQLite updateReminderDeliveryStatus error: $e');
      }
    }
  }

  /// Records the user's adherence acknowledgement for a reminder
  static Future<void> acknowledgeReminderHistoryItem(
    String reminderId,
    String adherenceStatus, {
    DateTime? acknowledgedAt,
    String? notes,
  }) async {
    final nowIso = (acknowledgedAt ?? DateTime.now()).toUtc().toIso8601String();
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        final rows = await db.query(
          'medication_reminder_history',
          where: 'reminder_id = ?',
          whereArgs: [reminderId],
        );
        String elderId = 'elder_default';
        if (rows.isNotEmpty) {
          elderId = rows.first['user_id']?.toString() ?? 'elder_default';
        }

        await db.update(
          'medication_reminder_history',
          {
            'adherence_status': adherenceStatus,
            'acknowledged_at': nowIso,
            'updated_at': nowIso,
            'sync_status': 'pending',
          },
          where: 'reminder_id = ?',
          whereArgs: [reminderId],
        );

        final opId = 'op_ack_$reminderId';
        await db.insert(
          'sync_queue',
          {
            'operation_id': opId,
            'elder_id': elderId,
            'action': 'acknowledge_reminder',
            'entity_id': reminderId,
            'data_json': jsonEncode({
              'reminder_id': reminderId,
              'adherence_status': adherenceStatus,
              'acknowledged_at': nowIso,
              'notes': notes,
            }),
            'client_timestamp': nowIso,
            'retry_count': 0,
            'status': 'pending',
          },
          conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
        );
        return;
      } catch (e) {
        debugPrint('SQLite acknowledgeReminderHistoryItem error: $e');
      }
    }
  }

  /// Retrieves reminder history for an elder
  static Future<List<Map<String, dynamic>>> getReminderHistory(
    String userId, {
    int limit = 50,
  }) async {
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        final rows = await db.query(
          'medication_reminder_history',
          where: 'user_id = ?',
          whereArgs: [userId],
          orderBy: 'scheduled_datetime DESC',
          limit: limit,
        );
        return rows.map((r) => Map<String, dynamic>.from(r)).toList();
      } catch (e) {
        debugPrint('SQLite getReminderHistory fallback: $e');
      }
    }

    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString('offline_rem_hist_$userId');
      if (raw == null || raw.isEmpty) return [];
      final List<dynamic> list = jsonDecode(raw);
      return list.map((e) => Map<String, dynamic>.from(e)).toList().reversed.take(limit).toList();
    } catch (_) {
      return [];
    }
  }

  /// Marks a specific reminder history item as synced
  static Future<void> markReminderHistorySynced(String reminderId) async {
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.update(
          'medication_reminder_history',
          {'sync_status': 'synced'},
          where: 'reminder_id = ?',
          whereArgs: [reminderId],
        );
        await db.delete(
          'sync_queue',
          where: 'entity_id = ? OR operation_id = ? OR operation_id = ?',
          whereArgs: [reminderId, 'op_rem_$reminderId', 'op_ack_$reminderId'],
        );
        return;
      } catch (_) {}
    }
  }

  // ---------------------------------------------------------------------------
  // BACKWARDS COMPATIBILITY & MEDICINES CACHE
  // ---------------------------------------------------------------------------

  static Future<void> saveLocalMedicines(
    String elderId,
    List<Map<String, dynamic>> medicines,
  ) async {
    await saveMedications(elderId, medicines);
  }

  static Future<List<Map<String, dynamic>>> getLocalMedicines(
    String elderId,
  ) async {
    final prefs = await SharedPreferences.getInstance();
    final raw = prefs.getString('$_keyOfflineMedsPrefix$elderId');
    if (raw == null || raw.isEmpty) return [];
    try {
      final List<dynamic> decoded = jsonDecode(raw);
      return decoded.map((e) => Map<String, dynamic>.from(e)).toList();
    } catch (_) {
      return [];
    }
  }

  static Future<void> queueSyncOperation(Map<String, dynamic> operation) async {
    final prefs = await SharedPreferences.getInstance();
    final queue = await getPendingSyncQueue();
    queue.add(operation);
    await prefs.setString(_keySyncQueue, jsonEncode(queue));
  }

  static Future<List<Map<String, dynamic>>> getPendingSyncQueue() async {
    final prefs = await SharedPreferences.getInstance();
    final raw = prefs.getString(_keySyncQueue);
    if (raw == null || raw.isEmpty) return [];
    try {
      final List<dynamic> decoded = jsonDecode(raw);
      return decoded.map((e) => Map<String, dynamic>.from(e)).toList();
    } catch (_) {
      return [];
    }
  }

  static Future<void> removeSyncedOperations(
    List<String> syncedOperationIds,
  ) async {
    final prefs = await SharedPreferences.getInstance();
    final queue = await getPendingSyncQueue();
    final remaining = queue
        .where((op) => !syncedOperationIds.contains(op['operation_id']))
        .toList();
    await prefs.setString(_keySyncQueue, jsonEncode(remaining));
  }

  // ---------------------------------------------------------------------------
  // ELDER PROFILE AND CAREGIVER REPOSITORY
  // ---------------------------------------------------------------------------

  /// Saves or updates the elder profile locally (SQLite + Prefs + Memory)
  static Future<void> saveElderProfileLocally(Map<String, dynamic> profile) async {
    final elderId = profile['elder_id']?.toString() ?? profile['id']?.toString() ?? _memoryStore[_keyElderId];
    if (elderId == null || elderId.isEmpty) return;

    final name = profile['name']?.toString() ?? _memoryStore[_keyElderName] ?? '';
    final gender = profile['gender']?.toString();
    final dob = profile['date_of_birth']?.toString();
    final age = profile['age'] != null ? int.tryParse(profile['age'].toString()) : null;
    final phone = profile['phone_number']?.toString();
    final lang = profile['preferred_language']?.toString() ?? 'ml';
    final address = profile['address']?.toString();
    final emergency = profile['emergency_contact']?.toString();
    final cgName = profile['caregiver_name']?.toString();
    final cgRel = profile['caregiver_relationship']?.toString();
    final cgPhone = profile['caregiver_phone']?.toString();
    final cgEmail = profile['caregiver_email']?.toString();
    final cgCode = profile['caregiver_linking_code']?.toString() ?? _memoryStore[_keyCaregiverCode] ?? '';

    // Memory store
    _memoryStore[_keyElderName] = name;
    _memoryStore[_keyLanguage] = lang;
    if (gender != null) {
      _memoryStore[_keyGender] = gender;
    } else {
      _memoryStore.remove(_keyGender);
    }
    if (dob != null) {
      _memoryStore[_keyDob] = dob;
    } else {
      _memoryStore.remove(_keyDob);
    }
    if (age != null) {
      _memoryStore[_keyAge] = age.toString();
    } else {
      _memoryStore.remove(_keyAge);
    }
    if (phone != null) {
      _memoryStore[_keyPhone] = phone;
    } else {
      _memoryStore.remove(_keyPhone);
    }
    if (address != null) {
      _memoryStore[_keyAddress] = address;
    } else {
      _memoryStore.remove(_keyAddress);
    }
    if (emergency != null) {
      _memoryStore[_keyEmergencyContact] = emergency;
    } else {
      _memoryStore.remove(_keyEmergencyContact);
    }
    if (cgName != null) {
      _memoryStore[_keyCaregiverName] = cgName;
    } else {
      _memoryStore.remove(_keyCaregiverName);
    }
    if (cgRel != null) {
      _memoryStore[_keyCaregiverRelationship] = cgRel;
    } else {
      _memoryStore.remove(_keyCaregiverRelationship);
    }
    if (cgPhone != null) {
      _memoryStore[_keyCaregiverPhone] = cgPhone;
    } else {
      _memoryStore.remove(_keyCaregiverPhone);
    }
    if (cgEmail != null) {
      _memoryStore[_keyCaregiverEmail] = cgEmail;
    } else {
      _memoryStore.remove(_keyCaregiverEmail);
    }
    if (cgCode.isNotEmpty) {
      _memoryStore[_keyCaregiverCode] = cgCode;
    }

    // Prefs
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_keyElderName, name);
      await prefs.setString(_keyLanguage, lang);
      if (gender != null) {
        await prefs.setString(_keyGender, gender);
      } else {
        await prefs.remove(_keyGender);
      }
      if (dob != null) {
        await prefs.setString(_keyDob, dob);
      } else {
        await prefs.remove(_keyDob);
      }
      if (age != null) {
        await prefs.setInt(_keyAge, age);
      } else {
        await prefs.remove(_keyAge);
      }
      if (phone != null) {
        await prefs.setString(_keyPhone, phone);
      } else {
        await prefs.remove(_keyPhone);
      }
      if (address != null) {
        await prefs.setString(_keyAddress, address);
      } else {
        await prefs.remove(_keyAddress);
      }
      if (emergency != null) {
        await prefs.setString(_keyEmergencyContact, emergency);
      } else {
        await prefs.remove(_keyEmergencyContact);
      }
      if (cgName != null) {
        await prefs.setString(_keyCaregiverName, cgName);
      } else {
        await prefs.remove(_keyCaregiverName);
      }
      if (cgRel != null) {
        await prefs.setString(_keyCaregiverRelationship, cgRel);
      } else {
        await prefs.remove(_keyCaregiverRelationship);
      }
      if (cgPhone != null) {
        await prefs.setString(_keyCaregiverPhone, cgPhone);
      } else {
        await prefs.remove(_keyCaregiverPhone);
      }
      if (cgEmail != null) {
        await prefs.setString(_keyCaregiverEmail, cgEmail);
      } else {
        await prefs.remove(_keyCaregiverEmail);
      }
      if (cgCode.isNotEmpty) {
        await prefs.setString(_keyCaregiverCode, cgCode);
      }
    } catch (_) {}

    // SQLite
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.insert(
          'elder_profiles',
          {
            'elder_id': elderId,
            'name': name,
            'login_identifier': profile['login_identifier']?.toString(),
            'gender': gender,
            'date_of_birth': dob,
            'age': age,
            'phone_number': phone,
            'preferred_language': lang,
            'address': address,
            'emergency_contact': emergency,
            'caregiver_name': cgName,
            'caregiver_relationship': cgRel,
            'caregiver_phone': cgPhone,
            'caregiver_email': cgEmail,
            'caregiver_linking_code': cgCode,
            'updated_at': DateTime.now().toUtc().toIso8601String(),
            'sync_status': profile['sync_status']?.toString() ?? 'synced',
          },
          conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
        );
      } catch (_) {}
    }
  }

  /// Retrieves local elder profile from SQLite or Preferences
  static Future<Map<String, dynamic>> getElderProfileLocally(String elderId) async {
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        final rows = await db.query(
          'elder_profiles',
          where: 'elder_id = ?',
          whereArgs: [elderId],
          limit: 1,
        );
        if (rows.isNotEmpty) {
          return Map<String, dynamic>.from(rows.first);
        }
      } catch (_) {}
    }

    final session = await getActiveSession();
    return session ?? {'elder_id': elderId};
  }

  /// Fetches profile from server with offline fallback
  static Future<Map<String, dynamic>?> fetchServerProfile({
    required String baseUrl,
    required String token,
    http.Client? httpClient,
  }) async {
    final client = httpClient ?? http.Client();
    try {
      final response = await client.get(
        Uri.parse('$baseUrl/api/auth/me'),
        headers: {
          'Authorization': 'Bearer $token',
          'Content-Type': 'application/json',
        },
      );

      if (response.statusCode == 200) {
        final data = jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;
        await saveElderProfileLocally(data);
        return data;
      }
    } catch (e) {
      debugPrint('fetchServerProfile offline fallback: $e');
    } finally {
      if (httpClient == null) {
        client.close();
      }
    }

    // Offline fallback
    final session = await getActiveSession();
    if (session != null && session['elder_id'] != null) {
      return getElderProfileLocally(session['elder_id']!);
    }
    return null;
  }

  /// Updates profile with optimistic local save and background sync queue on failure
  static Future<Map<String, dynamic>> updateProfileWithSync({
    required String baseUrl,
    required String token,
    required String elderId,
    required Map<String, dynamic> profileUpdates,
    http.Client? httpClient,
  }) async {
    // 1. Optimistic local update
    final localMap = Map<String, dynamic>.from(profileUpdates);
    localMap['elder_id'] = elderId;
    localMap['sync_status'] = 'pending';
    await saveElderProfileLocally(localMap);

    // 2. Try network call
    final client = httpClient ?? http.Client();
    bool networkSuccess = false;
    Map<String, dynamic>? serverResponse;

    try {
      final response = await client.put(
        Uri.parse('$baseUrl/api/auth/profile'),
        headers: {
          'Authorization': 'Bearer $token',
          'Content-Type': 'application/json',
        },
        body: jsonEncode(profileUpdates),
      );

      if (response.statusCode == 200) {
        networkSuccess = true;
        serverResponse = jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;
        serverResponse['sync_status'] = 'synced';
        await saveElderProfileLocally(serverResponse);
      }
    } catch (e) {
      debugPrint('updateProfileWithSync network error: $e');
    } finally {
      if (httpClient == null) {
        client.close();
      }
    }

    // 3. Queue for sync if network didn't succeed
    if (!networkSuccess) {
      final opId = 'op_prof_${DateTime.now().millisecondsSinceEpoch}';
      final syncOp = {
        'operation_id': opId,
        'elder_id': elderId,
        'action': 'update_profile',
        'entity_id': elderId,
        'data': profileUpdates,
        'client_timestamp': DateTime.now().toUtc().toIso8601String(),
        'status': 'pending',
      };

      if (!kIsWeb) {
        try {
          final db = await getDatabase();
          await db.insert(
            'sync_queue',
            {
              'operation_id': opId,
              'elder_id': elderId,
              'action': 'update_profile',
              'entity_id': elderId,
              'data_json': jsonEncode(profileUpdates),
              'client_timestamp': syncOp['client_timestamp'],
              'retry_count': 0,
              'status': 'pending',
            },
            conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
          );
        } catch (_) {}
      }
      await queueSyncOperation(syncOp);
    }

    return {
      'success': true,
      'synced': networkSuccess,
      'data': serverResponse ?? localMap,
      'message': networkSuccess
          ? 'Profile updated successfully'
          : 'Profile saved offline. Will sync when connected.',
    };
  }

  /// Updates caregiver details with optimistic local save and background sync queue
  static Future<Map<String, dynamic>> updateCaregiverWithSync({
    required String baseUrl,
    required String token,
    required String elderId,
    required Map<String, dynamic> caregiverUpdates,
    http.Client? httpClient,
  }) async {
    // 1. Optimistic local update
    final localMap = Map<String, dynamic>.from(caregiverUpdates);
    localMap['elder_id'] = elderId;
    localMap['sync_status'] = 'pending';
    await saveElderProfileLocally(localMap);

    // 2. Try network call
    final client = httpClient ?? http.Client();
    bool networkSuccess = false;
    Map<String, dynamic>? serverResponse;

    try {
      final response = await client.put(
        Uri.parse('$baseUrl/api/auth/caregiver'),
        headers: {
          'Authorization': 'Bearer $token',
          'Content-Type': 'application/json',
        },
        body: jsonEncode(caregiverUpdates),
      );

      if (response.statusCode == 200) {
        networkSuccess = true;
        serverResponse = jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;
        serverResponse['sync_status'] = 'synced';
        await saveElderProfileLocally(serverResponse);
      }
    } catch (e) {
      debugPrint('updateCaregiverWithSync network error: $e');
    } finally {
      if (httpClient == null) {
        client.close();
      }
    }

    // 3. Queue for sync if offline
    if (!networkSuccess) {
      final opId = 'op_cg_${DateTime.now().millisecondsSinceEpoch}';
      final syncOp = {
        'operation_id': opId,
        'elder_id': elderId,
        'action': 'update_caregiver',
        'entity_id': elderId,
        'data': caregiverUpdates,
        'client_timestamp': DateTime.now().toUtc().toIso8601String(),
        'status': 'pending',
      };

      if (!kIsWeb) {
        try {
          final db = await getDatabase();
          await db.insert(
            'sync_queue',
            {
              'operation_id': opId,
              'elder_id': elderId,
              'action': 'update_caregiver',
              'entity_id': elderId,
              'data_json': jsonEncode(caregiverUpdates),
              'client_timestamp': syncOp['client_timestamp'],
              'retry_count': 0,
              'status': 'pending',
            },
            conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
          );
        } catch (_) {}
      }
      await queueSyncOperation(syncOp);
    }

    return {
      'success': true,
      'synced': networkSuccess,
      'data': serverResponse ?? localMap,
      'message': networkSuccess
          ? 'Caregiver details updated successfully'
          : 'Caregiver details saved offline. Will sync when connected.',
    };
  }

  // ---------------------------------------------------------------------------
  // EMERGENCY SOS ALERTS (OFFLINE PERSISTENCE & QUEUE)
  // ---------------------------------------------------------------------------

  static const String _keyOfflineAlertsPrefix = 'offline_emergency_alerts_';

  /// Saves an emergency alert locally before network dispatch to guarantee zero data loss
  static Future<void> saveEmergencyAlertLocally({
    required String id,
    required String elderId,
    required String elderName,
    required String timestamp,
    double? latitude,
    double? longitude,
    String? address,
    double? accuracy,
    String? emergencyContact,
    String? caregiverName,
    String? caregiverPhone,
    String? notes,
    String syncStatus = 'pending',
  }) async {
    final alertMap = {
      'id': id,
      'elder_id': elderId,
      'elder_name': elderName,
      'status': 'active',
      'timestamp': timestamp,
      'location_latitude': latitude,
      'location_longitude': longitude,
      'location_address': address,
      'location_accuracy': accuracy,
      'emergency_contact': emergencyContact,
      'caregiver_name': caregiverName,
      'caregiver_phone': caregiverPhone,
      'notes': notes,
      'sync_status': syncStatus,
      'synced_at': syncStatus == 'synced' ? DateTime.now().toUtc().toIso8601String() : null,
    };

    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.insert(
          'emergency_alerts',
          alertMap,
          conflictAlgorithm: sqflite.ConflictAlgorithm.replace,
        );
      } catch (e) {
        debugPrint('Error inserting emergency alert into SQLite: $e');
      }
    }

    // Always mirror to SharedPreferences for Web / fallback
    try {
      final prefs = await SharedPreferences.getInstance();
      final key = '$_keyOfflineAlertsPrefix$elderId';
      final existingRaw = prefs.getString(key);
      List<dynamic> list = existingRaw != null ? jsonDecode(existingRaw) : [];
      list.removeWhere((item) => item is Map && item['id'] == id);
      list.insert(0, alertMap);
      if (list.length > 50) list = list.sublist(0, 50);
      await prefs.setString(key, jsonEncode(list));
    } catch (e) {
      debugPrint('Error saving emergency alert to SharedPreferences: $e');
    }
  }

  /// Marks an emergency alert as successfully delivered and synced to the central server
  static Future<void> markEmergencyAlertSynced(String alertId, {String? serverAlertId}) async {
    final nowIso = DateTime.now().toUtc().toIso8601String();
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        await db.update(
          'emergency_alerts',
          {
            'sync_status': 'synced',
            'synced_at': nowIso,
          },
          where: 'id = ?',
          whereArgs: [alertId],
        );
      } catch (e) {
        debugPrint('Error marking emergency alert synced in SQLite: $e');
      }
    }

    try {
      final prefs = await SharedPreferences.getInstance();
      final keys = prefs.getKeys().where((k) => k.startsWith(_keyOfflineAlertsPrefix));
      for (final key in keys) {
        final raw = prefs.getString(key);
        if (raw != null) {
          final list = jsonDecode(raw) as List<dynamic>;
          bool changed = false;
          for (final item in list) {
            if (item is Map && item['id'] == alertId) {
              item['sync_status'] = 'synced';
              item['synced_at'] = nowIso;
              changed = true;
            }
          }
          if (changed) {
            await prefs.setString(key, jsonEncode(list));
          }
        }
      }
    } catch (_) {}
  }

  /// Retrieves pending unsent emergency alerts for synchronization retry
  static Future<List<Map<String, dynamic>>> getPendingEmergencyAlerts(String elderId) async {
    if (!kIsWeb) {
      try {
        final db = await getDatabase();
        final rows = await db.query(
          'emergency_alerts',
          where: 'elder_id = ? AND sync_status = ?',
          whereArgs: [elderId, 'pending'],
          orderBy: 'timestamp ASC',
        );
        return rows.map((r) => Map<String, dynamic>.from(r)).toList();
      } catch (e) {
        debugPrint('Error querying pending alerts from SQLite: $e');
      }
    }

    try {
      final prefs = await SharedPreferences.getInstance();
      final key = '$_keyOfflineAlertsPrefix$elderId';
      final raw = prefs.getString(key);
      if (raw != null) {
        final list = jsonDecode(raw) as List<dynamic>;
        return list
            .whereType<Map<String, dynamic>>()
            .where((m) => m['sync_status'] == 'pending')
            .toList();
      }
    } catch (_) {}

    return [];
  }

  /// Retries sending all pending emergency alerts to the central server
  static Future<int> syncPendingEmergencyAlerts(String baseUrl, String token, {String? targetElderId, http.Client? httpClient}) async {
    final elderId = targetElderId ?? (await getActiveSession())?['elder_id'];
    if (elderId == null || elderId.isEmpty) return 0;

    final pending = await getPendingEmergencyAlerts(elderId);
    if (pending.isEmpty) return 0;

    final client = httpClient ?? http.Client();
    int syncedCount = 0;
    try {
      for (final alert in pending) {
        try {
          final payload = <String, dynamic>{
            'elder_id': elderId,
            'client_timestamp': alert['timestamp'],
            'notes': alert['notes'],
          };
          if (alert['location_latitude'] != null) {
            payload['location'] = {
              'latitude': alert['location_latitude'],
              'longitude': alert['location_longitude'],
              'address': alert['location_address'],
              'accuracy': alert['location_accuracy'],
            };
          }

          final res = await client.post(
            Uri.parse('$baseUrl/api/emergency/sos'),
            headers: {
              'Content-Type': 'application/json',
              if (token.isNotEmpty) 'Authorization': 'Bearer $token',
            },
            body: jsonEncode(payload),
          ).timeout(const Duration(seconds: 10));

          if (res.statusCode == 200 || res.statusCode == 201) {
            await markEmergencyAlertSynced(alert['id'] as String);
            syncedCount++;
          }
        } catch (e) {
          debugPrint('Failed to sync emergency alert ${alert['id']}: $e');
        }
      }
    } finally {
      if (httpClient == null) {
        client.close();
      }
    }
    return syncedCount;
  }
}

