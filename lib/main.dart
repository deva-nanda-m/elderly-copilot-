import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:audioplayers/audioplayers.dart';
import 'package:flutter/material.dart';
import 'package:flutter_tts/flutter_tts.dart';
import 'package:http/http.dart' as http;
import 'package:flutter/foundation.dart';
import 'package:image_picker/image_picker.dart';
import 'package:speech_to_text/speech_to_text.dart' as stt;

import 'services/local_storage_service.dart';
import 'services/medication_reminder_service.dart';
import 'services/proactive_care_service.dart';
import 'services/web_camera_service.dart';
import 'screens/auth_screen.dart';
import 'screens/emergency_sos_dialog.dart';
import 'screens/profile_screen.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(const ElderCareApp());
}

// ============================================================
// APP - WITH SESSION RESTORATION & AUTH STATE
// ============================================================

class ElderCareApp extends StatefulWidget {
  const ElderCareApp({super.key});

  @override
  State<ElderCareApp> createState() => _ElderCareAppState();
}

class _ElderCareAppState extends State<ElderCareApp> {
  bool isCheckingSession = true;
  Map<String, String>? activeSession;

  @override
  void initState() {
    super.initState();
    _checkActiveSession();
  }

  Future<void> _checkActiveSession() async {
    final session = await LocalStorageService.getActiveSession();
    if (mounted) {
      setState(() {
        activeSession = session;
        isCheckingSession = false;
      });
    }
  }

  void _onAuthenticated(Map<String, String> session) {
    setState(() {
      activeSession = session;
    });
  }

  void _onLogout() {
    setState(() {
      activeSession = null;
    });
    LocalStorageService.clearSession();
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      debugShowCheckedModeBanner: false,
      title: 'ElderCare Copilot',
      theme: ThemeData(
        useMaterial3: true,
        colorScheme: ColorScheme.fromSeed(
          seedColor: const Color(0xFF72B8A7),
        ),
        scaffoldBackgroundColor: const Color(0xFFF4F8F6),
        fontFamily: 'Arial',
      ),
      home: isCheckingSession
          ? const Scaffold(
              backgroundColor: Color(0xFF0D1B1E),
              body: Center(
                child: CircularProgressIndicator(color: Color(0xFF4D8F80)),
              ),
            )
          : (activeSession == null
              ? AuthScreen(
                  key: const ValueKey('auth_screen'),
                  onAuthenticated: _onAuthenticated,
                )
              : ElderCareHome(
                  key: ValueKey('elder_${activeSession!['elder_id']}'),
                  session: activeSession!,
                  onLogout: _onLogout,
                )),
    );
  }
}

// ============================================================
// CHAT MESSAGE MODEL
// ============================================================

class ChatMessage {
  final String id;
  final String elderId;
  final String sessionId;
  final String text;
  final bool isUser;
  final String? audioUrl;
  final DateTime timestamp;
  final String syncStatus; // 'synced', 'pending', 'failed'
  final String interactionSource;

  ChatMessage({
    String? id,
    String? elderId,
    String? sessionId,
    required this.text,
    required this.isUser,
    this.audioUrl,
    DateTime? timestamp,
    this.syncStatus = 'synced',
    this.interactionSource = 'text',
  })  : id = id ?? 'msg_${elderId ?? "elder"}_${DateTime.now().millisecondsSinceEpoch}_${isUser ? "u" : "a"}',
        elderId = elderId ?? 'elder_default',
        sessionId = sessionId ?? 'session_default',
        timestamp = timestamp ?? DateTime.now();
}

// ============================================================
// HOME SCREEN
// ============================================================

class ElderCareHome extends StatefulWidget {
  final Map<String, String> session;
  final VoidCallback onLogout;
  @visibleForTesting
  final Future<void> Function(String text, {String? audioUrl, bool waitForCompletion})?
      testPlaySpeechOverride;

  const ElderCareHome({
    super.key,
    required this.session,
    required this.onLogout,
    this.testPlaySpeechOverride,
  });

  @override
  State<ElderCareHome> createState() => _ElderCareHomeState();
}

// ============================================================
// HOME SCREEN STATE
// ============================================================

class _ElderCareHomeState extends State<ElderCareHome>
    with TickerProviderStateMixin, WidgetsBindingObserver {
  // ----------------------------------------------------------
  // CONTROLLERS
  // ----------------------------------------------------------

  final TextEditingController messageController = TextEditingController();
  final ScrollController scrollController = ScrollController();

  // Audio & Voice engines
  AudioPlayer? _audioPlayer;
  AudioPlayer get audioPlayer => _audioPlayer ??= AudioPlayer();
  final FlutterTts flutterTts = FlutterTts();
  final stt.SpeechToText speechToText = stt.SpeechToText();

  // ----------------------------------------------------------
  // CHAT MESSAGES
  // ----------------------------------------------------------

  final List<ChatMessage> messages = [];

  // ----------------------------------------------------------
  // ANIMATION CONTROLLERS
  // ----------------------------------------------------------

  late AnimationController robotController;
  late AnimationController speakingWaveController;

  // ----------------------------------------------------------
  // STATES
  // ----------------------------------------------------------

  bool isThinking = false;
  bool isSpeaking = false;
  bool isListening = false;
  bool isSubmittingVoice = false;
  bool speechEnabled = false;
  String speechLocaleId = 'ml_IN';
  int _speechToken = 0;

  // ----------------------------------------------------------
  // FASTAPI BACKEND URLS & SESSION
  // ----------------------------------------------------------

  static const String baseUrl = "http://127.0.0.1:8000";
  static const String chatUrl = "$baseUrl/chat";

  String? _customElderName;
  String get elderId => widget.session['elder_id'] ?? 'elder_default';
  String get elderName => _customElderName ?? widget.session['name'] ?? 'അപ്പൂപ്പൻ';
  String get token => widget.session['token'] ?? '';
  late String sessionId;

  // ----------------------------------------------------------
  // STEP 3: PERSISTENCE & SYNC STATES
  // ----------------------------------------------------------

  bool isLoadingEarlier = false;
  bool hasEarlierMessages = true;
  String? offlineNotice;
  ChatMessage? pendingRetryMessage;
  bool _sessionStarted = false;
  bool _sessionEnded = false;

  // ----------------------------------------------------------
  // MEDICINE OCR & IMAGE SELECTION STATES
  // ----------------------------------------------------------

  Uint8List? _selectedImageBytes;
  String? _selectedImageName;

  @visibleForTesting
  void setSelectedImageForTesting(Uint8List? bytes, String? name) {
    setState(() {
      _selectedImageBytes = bytes;
      _selectedImageName = name;
    });
  }

  @visibleForTesting
  Uint8List? get selectedImageBytesForTesting => _selectedImageBytes;

  void _clearSelectedImage() {
    setState(() {
      _selectedImageBytes = null;
      _selectedImageName = null;
    });
  }

  Future<void> _pickMedicineImage(ImageSource source) async {
    // 1. Web Camera Viewfinder (Desktop/Chrome Web)
    // On Chrome, image_picker defaults to <input type="file"> which opens the Windows file explorer.
    // WebCameraService opens the browser webcam viewfinder directly using getUserMedia.
    if (source == ImageSource.camera && kIsWeb) {
      try {
        final bytes = await WebCameraService.captureFromWebcam(context);
        if (bytes == null) return; // User closed or cancelled

        if (bytes.lengthInBytes > 10 * 1024 * 1024) {
          if (mounted) {
            ScaffoldMessenger.of(context).showSnackBar(
              const SnackBar(
                backgroundColor: Color(0xFFC62828),
                content: Text(
                  "ഫോട്ടോയുടെ വലിപ്പം കൂടുതലാണ് (പരമാവധി 10MB). ദയവായി മറ്റൊരു ചിത്രം തിരഞ്ഞെടുക്കുക.",
                  style: TextStyle(fontSize: 14),
                ),
              ),
            );
          }
          return;
        }

        if (mounted) {
          setState(() {
            _selectedImageBytes = bytes;
            _selectedImageName =
                "camera_capture_${DateTime.now().millisecondsSinceEpoch}.jpg";
          });
        }
      } catch (e) {
        debugPrint("Web camera capture error: $e");
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              backgroundColor: const Color(0xFFC62828),
              content: Text(
                e.toString().replaceAll("Exception: ", ""),
                style: const TextStyle(fontSize: 14),
              ),
            ),
          );
        }
      }
      return;
    }

    // 2. Android Native Camera or Gallery Selection
    try {
      final picker = ImagePicker();
      final pickedFile = await picker.pickImage(
        source: source,
        maxWidth: 1600,
        maxHeight: 1600,
        imageQuality: 85,
      );
      if (pickedFile == null) return;

      final bytes = await pickedFile.readAsBytes();
      if (bytes.lengthInBytes > 10 * 1024 * 1024) {
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(
              backgroundColor: Color(0xFFC62828),
              content: Text(
                "ഫോട്ടോയുടെ വലിപ്പം കൂടുതലാണ് (പരമാവധി 10MB). ദയവായി മറ്റൊരു ചിത്രം തിരഞ്ഞെടുക്കുക.",
                style: TextStyle(fontSize: 14),
              ),
            ),
          );
        }
        return;
      }

      setState(() {
        _selectedImageBytes = bytes;
        _selectedImageName = pickedFile.name;
      });
    } catch (e) {
      debugPrint("Image picker error: $e");
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            backgroundColor: Color(0xFFC62828),
            content: Text(
              "ക്യാമറ അല്ലെങ്കിൽ ഫോട്ടോ അനുമതി ലഭ്യമായില്ല. ദയവായി അനുമതി നൽകുക.",
              style: TextStyle(fontSize: 14),
            ),
          ),
        );
      }
    }
  }

  Future<void> _sendOcrMedicineAnalysis({
    required Uint8List imageBytes,
    required String fileName,
    required String questionText,
  }) async {
    final userQuestionDisplay = questionText.isNotEmpty
        ? "📷 $questionText"
        : "📷 ഈ മരുന്ന് ഏതാണ്? എന്തിനുള്ളതാണ്?";

    final userMsgId = 'msg_${elderId}_${DateTime.now().millisecondsSinceEpoch}_u';
    final userMsg = ChatMessage(
      id: userMsgId,
      elderId: elderId,
      sessionId: sessionId,
      text: userQuestionDisplay,
      isUser: true,
      timestamp: DateTime.now(),
      syncStatus: 'pending',
    );

    const ocrMeta = {
      'interaction_type': 'user_initiated',
      'interaction_source': 'ocr',
    };
    if (!_sessionStarted) {
      _sessionStarted = true;
      await LocalStorageService.startInteractionSession(
        elderId: elderId,
        sessionId: sessionId,
        interactionType: 'user_initiated',
        interactionSource: 'ocr',
      );
    }

    await LocalStorageService.saveChatMessage(
      id: userMsg.id,
      elderId: userMsg.elderId,
      sessionId: userMsg.sessionId,
      role: 'user',
      text: userMsg.text,
      timestamp: userMsg.timestamp,
      metadata: ocrMeta,
      syncStatus: 'pending',
    );

    setState(() {
      messages.add(userMsg);
      isThinking = true;
      _selectedImageBytes = null;
      _selectedImageName = null;
    });
    messageController.clear();
    scrollToBottom();

    try {
      final uri = Uri.parse("$baseUrl/api/ocr/analyze");
      final request = http.MultipartRequest("POST", uri);
      if (token.isNotEmpty) {
        request.headers["Authorization"] = "Bearer $token";
      }
      request.fields["elder_id"] = elderId;
      request.fields["session_id"] = sessionId;
      request.fields["message_id"] = userMsg.id;
      request.fields["interaction_source"] = "ocr";
      if (questionText.isNotEmpty) {
        request.fields["question"] = questionText;
      }

      request.files.add(
        http.MultipartFile.fromBytes(
          "file",
          imageBytes,
          filename: fileName.isNotEmpty ? fileName : "medicine.jpg",
        ),
      );

      final streamedResponse =
          await request.send().timeout(const Duration(seconds: 45));
      final response = await http.Response.fromStream(streamedResponse);

      if (response.statusCode == 200) {
        final data = jsonDecode(utf8.decode(response.bodyBytes));
        final rawReply = data["reply"] ?? data["response"] ?? data["text"] ?? "മരുന്നിന്റെ വിവരം ലഭ്യമായില്ല.";
        final reply = _sanitizeResponseText(rawReply.toString());
        final audioUrl = data["audio_url"] as String?;

        final botMsgId = data["message_id"] ??
            'msg_${elderId}_${DateTime.now().millisecondsSinceEpoch}_b';
        await LocalStorageService.markMessageSynced(userMsg.id);
        final botMsg = ChatMessage(
          id: botMsgId,
          elderId: elderId,
          sessionId: sessionId,
          text: reply,
          isUser: false,
          audioUrl: audioUrl,
          timestamp: DateTime.now(),
          syncStatus: 'synced',
        );

        await LocalStorageService.saveChatMessage(
          id: botMsg.id,
          elderId: botMsg.elderId,
          sessionId: botMsg.sessionId,
          role: 'assistant',
          text: botMsg.text,
          audioUrl: botMsg.audioUrl,
          timestamp: botMsg.timestamp,
          metadata: ocrMeta,
          syncStatus: 'synced',
        );

        if (mounted) {
          setState(() {
            messages.add(botMsg);
            isThinking = false;
          });
          scrollToBottom();
          playSpeech(reply, audioUrl: audioUrl);
        }
      } else {
        throw Exception("Server status ${response.statusCode}");
      }
    } catch (e) {
      debugPrint("OCR upload failed: $e");
      if (mounted) {
        setState(() {
          isThinking = false;
          messages.add(
            ChatMessage(
              text:
                  "ക്ഷമിക്കണം, മരുന്നിന്റെ ഫോട്ടോ പരിശോധിക്കാൻ കഴിഞ്ഞില്ല. ദയവായി വീണ്ടും ശ്രമിക്കാമോ?",
              isUser: false,
            ),
          );
        });
        scrollToBottom();
      }
    }
  }

  // ==========================================================
  // LOCAL HISTORY PERSISTENCE (SQLITE)
  // ==========================================================

  Future<void> _loadLocalHistory() async {
    final cached = await LocalStorageService.getChatHistory(
      elderId: elderId,
      limit: 30,
    );
    if (mounted) {
      setState(() {
        messages.clear();
        for (final item in cached) {
          messages.add(
            ChatMessage(
              id: item['id']?.toString(),
              elderId: item['elder_id']?.toString() ?? elderId,
              sessionId: item['session_id']?.toString() ?? sessionId,
              text: item['text']?.toString() ?? '',
              isUser: (item['role'] == 'user' || item['is_user'] == true),
              audioUrl: item['audio_url']?.toString(),
              timestamp: item['timestamp'] != null
                  ? DateTime.tryParse(item['timestamp'].toString()) ?? DateTime.now()
                  : DateTime.now(),
              syncStatus: item['sync_status']?.toString() ?? 'synced',
            ),
          );
        }
        hasEarlierMessages = cached.length >= 30;
      });
      scrollToBottom();

      // Recover any unclosed sessions from unexpected app closure before syncing
      await LocalStorageService.recoverUnclosedSessions(
        elderId: elderId,
        currentSessionId: sessionId,
      );

      // Trigger duplicate-safe sync for any offline messages
      _triggerBackgroundSync();
    }
  }

  Future<void> _loadEarlierMessages() async {
    if (isLoadingEarlier || messages.isEmpty) return;
    setState(() => isLoadingEarlier = true);

    try {
      final oldestTime = messages.first.timestamp;
      final earlier = await LocalStorageService.getEarlierMessages(
        elderId: elderId,
        beforeTimestamp: oldestTime,
        limit: 20,
      );

      if (mounted) {
        setState(() {
          if (earlier.isEmpty) {
            hasEarlierMessages = false;
          } else {
            final prepended = earlier.map((item) {
              return ChatMessage(
                id: item['id']?.toString(),
                elderId: item['elder_id']?.toString() ?? elderId,
                sessionId: item['session_id']?.toString() ?? sessionId,
                text: item['text']?.toString() ?? '',
                isUser: (item['role'] == 'user' || item['is_user'] == true),
                audioUrl: item['audio_url']?.toString(),
                timestamp: item['timestamp'] != null
                    ? DateTime.tryParse(item['timestamp'].toString()) ?? DateTime.now()
                    : DateTime.now(),
                syncStatus: item['sync_status']?.toString() ?? 'synced',
              );
            }).toList();

            messages.insertAll(0, prepended);
            if (earlier.length < 20) {
              hasEarlierMessages = false;
            }
          }
        });
      }
    } catch (e) {
      debugPrint("Error loading earlier messages: $e");
    } finally {
      if (mounted) {
        setState(() => isLoadingEarlier = false);
      }
    }
  }

  Future<void> _triggerBackgroundSync() async {
    if (token.isEmpty) return;
    try {
      await LocalStorageService.syncPendingQueue(
        elderId: elderId,
        token: token,
        baseUrl: baseUrl,
      );
    } catch (_) {}
  }

  // ----------------------------------------------------------
  // PROACTIVE MEDICATION REMINDERS STATE & METHODS (VOICE-BASED)
  // ----------------------------------------------------------

  StreamSubscription<MedicationReminderItem>? _reminderSubscription;
  bool _isDeliveringMedicationVoiceFlow = false;
  MedicationReminderItem? _awaitingVoiceConfirmationReminder;
  MedicationReminderItem? _fallbackReminder;
  bool _isAppInForeground = true;
  int _medicationClarificationAttempts = 0;
  Timer? _medicationListenTimeoutTimer;
  void Function(String errorMsg)? _medicationSttErrorHandler;
  Completer<void>? _activeSpeechCompleter;
  List<Map<String, dynamic>> activeMedications = [];

  bool get _isForegroundReady {
    final ls = WidgetsBinding.instance.lifecycleState;
    return _isAppInForeground &&
        (ls == null ||
            ls == AppLifecycleState.resumed ||
            ls == AppLifecycleState.inactive);
  }

  void _completeActiveSpeech() {
    if (_activeSpeechCompleter != null && !_activeSpeechCompleter!.isCompleted) {
      _activeSpeechCompleter!.complete();
    }
  }

  Future<void> _initMedicationReminders() async {
    await MedicationReminderService.instance.initialize(
      onForegroundReminder: (reminder) {
        if (mounted) {
          _handleForegroundReminder(reminder);
        }
      },
      conversationBusyChecker: () => (isSpeaking ||
          isListening ||
          isThinking ||
          _isDeliveringMedicationVoiceFlow ||
          _awaitingVoiceConfirmationReminder != null),
      activeElderIdProvider: () => elderId,
    );

    await MedicationReminderService.instance.requestPermissions();
    await _loadAndSyncMedications();

    ProactiveCareService.instance.startBackendCheckinPolling(
      elderId: elderId,
      baseUrl: baseUrl,
      token: token,
      isConversationBusy: () => (isSpeaking ||
          isListening ||
          isThinking ||
          _isDeliveringMedicationVoiceFlow ||
          _awaitingVoiceConfirmationReminder != null),
      onCheckinReceived: _handleIncomingProactiveCheckin,
    );
  }

  Future<void> _handleIncomingProactiveCheckin(Map<String, dynamic> checkin) async {
    if (!mounted) return;
    final promptText = _sanitizeResponseText(checkin['prompt_text']?.toString() ?? '');
    if (promptText.isEmpty) return;

    final proactiveSessionId = checkin['session_id']?.toString();
    if (proactiveSessionId != null && proactiveSessionId.isNotEmpty && proactiveSessionId != sessionId) {
      if (_sessionStarted) {
        await _endCurrentSession(status: 'completed');
      }
      sessionId = proactiveSessionId;
      _sessionStarted = true;
      _sessionEnded = false;
    }

    final targetSessId = proactiveSessionId ?? sessionId;
    final audioUrl = checkin['audio_url']?.toString();
    final msgId = 'msg_${elderId}_${checkin['id'] ?? DateTime.now().millisecondsSinceEpoch}_a';
    if (messages.any((m) => m.id == msgId)) return;

    final botMsg = ChatMessage(
      id: msgId,
      elderId: elderId,
      sessionId: targetSessId,
      text: promptText,
      isUser: false,
      audioUrl: audioUrl,
      timestamp: DateTime.now(),
      syncStatus: 'synced',
      interactionSource: 'proactive_checkin',
    );

    await LocalStorageService.saveChatMessage(
      id: botMsg.id,
      elderId: botMsg.elderId,
      sessionId: botMsg.sessionId,
      role: 'assistant',
      text: botMsg.text,
      audioUrl: botMsg.audioUrl,
      timestamp: botMsg.timestamp,
      metadata: const {
        'interaction_type': 'system_initiated',
        'interaction_source': 'proactive_checkin',
      },
      syncStatus: 'synced',
    );

    if (mounted) {
      setState(() {
        messages.add(botMsg);
      });
      scrollToBottom();
      await playSpeech(promptText, audioUrl: audioUrl);
    }
  }

  Future<void> _loadAndSyncMedications() async {
    var meds = await LocalStorageService.getMedications(elderId);

    if (token.isNotEmpty) {
      try {
        final res = await http.get(
          Uri.parse('$baseUrl/api/elders/$elderId/medications'),
          headers: {'Authorization': 'Bearer $token'},
        ).timeout(const Duration(seconds: 8));

        if (res.statusCode == 200) {
          final data = jsonDecode(utf8.decode(res.bodyBytes));
          final List<dynamic> remoteMeds = data['medications'] ?? [];
          if (remoteMeds.isNotEmpty) {
            final converted = remoteMeds.map((m) => Map<String, dynamic>.from(m)).toList();
            await LocalStorageService.saveMedications(elderId, converted);
            meds = converted;
          }
        }
      } catch (e) {
        debugPrint("[MedicationReminder] Remote medication fetch warning (offline fallback): $e");
      }
    }

    if (meds.isEmpty) {
      final now = DateTime.now();
      final sampleHour = now.hour;
      final sampleMin = (now.minute + 2) % 60;
      final sampleTime = "${sampleHour.toString().padLeft(2, '0')}:${sampleMin.toString().padLeft(2, '0')}";

      meds = [
        {
          'id': 'med_${elderId}_metformin',
          'elder_id': elderId,
          'name': 'Metformin',
          'dosage': '500 mg (1 ഗുളിക)',
          'schedules': [
            {'time': '08:00 AM', 'dose': '1 tablet', 'meal_relation': 'after_breakfast', 'time_of_day': '08:00 AM'},
            {'time': sampleTime, 'dose': '1 tablet', 'meal_relation': 'after_food', 'time_of_day': sampleTime},
            {'time': '20:00', 'dose': '1 tablet', 'meal_relation': 'after_dinner', 'time_of_day': '08:00 PM'},
          ],
          'instructions': 'ഭക്ഷണത്തിന് ശേഷം വെള്ളത്തോടൊപ്പം കഴിക്കുക',
          'is_active': 1,
          'prescribed_by': 'ഡോ. സുരേഷ് കുമാർ (Authorized Physician)',
          'created_at': DateTime.now().toUtc().toIso8601String(),
          'updated_at': DateTime.now().toUtc().toIso8601String(),
        },
        {
          'id': 'med_${elderId}_amlodipine',
          'elder_id': elderId,
          'name': 'Amlodipine',
          'dosage': '5 mg (1 ഗുളിക)',
          'schedules': [
            {'time': '09:00 AM', 'dose': '1 tablet', 'meal_relation': 'morning', 'time_of_day': '09:00 AM'},
          ],
          'instructions': 'രാവിലെ പ്രഭാതഭക്ഷണത്തിന് ശേഷം',
          'is_active': 1,
          'prescribed_by': 'ഡോ. സുരേഷ് കുമാർ (Authorized Physician)',
          'created_at': DateTime.now().toUtc().toIso8601String(),
          'updated_at': DateTime.now().toUtc().toIso8601String(),
        },
      ];
      await LocalStorageService.saveMedications(elderId, meds);
    }

    if (mounted) {
      setState(() {
        activeMedications = meds;
      });
    }

    await MedicationReminderService.instance.rescheduleAllActiveReminders(elderId, baseUrl: baseUrl, token: token);
  }

  Future<void> _handleForegroundReminder(MedicationReminderItem reminder) async {
    if (!mounted) return;
    if (_isDeliveringMedicationVoiceFlow ||
        _awaitingVoiceConfirmationReminder != null ||
        isSpeaking ||
        isListening ||
        isThinking) {
      debugPrint(
          "[MedicationReminder] Conversation busy; queuing reminder: ${reminder.medicineName}");
      MedicationReminderService.instance.queuePendingReminder(reminder);
      return;
    }

    _isDeliveringMedicationVoiceFlow = true;
    _awaitingVoiceConfirmationReminder = reminder;
    _fallbackReminder = null;
    _medicationClarificationAttempts = 0;
    ProactiveCareService.instance.setActiveReminder(reminder);
    debugPrint(
        "[MedicationReminder] Voice reminder triggered for ${reminder.medicineName} at ${reminder.scheduledTime}");

    final promptText = reminder.malayalamPrompt;
    final medSummary = reminder.medicines.length > 1
        ? reminder.medicines.map((m) => m['medicine_name']).join(', ')
        : "${reminder.medicineName} (${reminder.dosage})";

    // Preserve active session if already started; otherwise start a proactive_reminder session
    if (!_sessionStarted) {
      _sessionStarted = true;
      _sessionEnded = false;
      await LocalStorageService.startInteractionSession(
        elderId: elderId,
        sessionId: sessionId,
        interactionType: 'system_initiated',
        interactionSource: 'proactive_reminder',
      );
    }

    final reminderMsgId =
        'msg_${elderId}_rem_${reminder.reminderId}_${DateTime.now().millisecondsSinceEpoch}_a';
    final reminderBotMsg = ChatMessage(
      id: reminderMsgId,
      elderId: elderId,
      sessionId: sessionId,
      text: promptText,
      isUser: false,
      timestamp: DateTime.now(),
      syncStatus: 'synced',
      interactionSource: 'proactive_reminder',
    );
    await LocalStorageService.saveChatMessage(
      id: reminderBotMsg.id,
      elderId: elderId,
      sessionId: sessionId,
      role: 'assistant',
      text: promptText,
      timestamp: reminderBotMsg.timestamp,
      metadata: {
        'interaction_type': 'system_initiated',
        'interaction_source': 'proactive_reminder',
        'reminder_id': reminder.reminderId,
      },
      syncStatus: 'synced',
    );

    if (mounted) {
      setState(() {
        messages.add(reminderBotMsg);
      });
      scrollToBottom();
    }

    // Show non-blocking high-contrast status snackbar
    if (mounted) {
      try {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            duration: const Duration(seconds: 6),
            backgroundColor: const Color(0xFF00796B),
            behavior: SnackBarBehavior.floating,
            content: Row(
              children: [
                const Icon(Icons.medication_rounded, color: Colors.white, size: 28),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(
                    "💊 മരുന്ന് സമയം: $medSummary",
                    style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 16),
                  ),
                ),
              ],
            ),
          ),
        );
      } catch (_) {}
    }

    // If app is not in foreground, do NOT attempt automatic TTS/mic activation;
    // keep non-blocking fallback banner ready when elder returns to foreground.
    if (!_isForegroundReady) {
      _finishMedicationVoiceFlowToFallback(reminder);
      return;
    }

    // 1. Speak natural Malayalam reminder + question ("...കഴിച്ചോ?") and await completion
    await _speakReminderPrompt(promptText, waitForCompletion: true);
    ProactiveCareService.instance.markReminderDelivered(reminder.reminderId);

    // 2. Automatically activate existing STT to listen for Malayalam voice confirmation
    if (mounted && _isForegroundReady && _awaitingVoiceConfirmationReminder?.reminderId == reminder.reminderId) {
      await _startMedicationVoiceListening(reminder);
    } else {
      _finishMedicationVoiceFlowToFallback(reminder);
    }
  }

  Future<void> _speakReminderPrompt(
    String promptText, {
    bool waitForCompletion = false,
  }) async {
    debugPrint("[MedicationReminder] Speaking reminder prompt: $promptText");
    try {
      await playSpeech(promptText, waitForCompletion: waitForCompletion);
      debugPrint("[MedicationReminder] Reminder speech playback finished");
    } catch (e) {
      debugPrint(
          "[MedicationReminder] Speech playback error: $e. Using local flutterTts fallback.");
      try {
        if (mounted) setState(() => isSpeaking = true);
        await flutterTts.speak(promptText);
      } catch (err) {
        debugPrint("[MedicationReminder] flutterTts fallback error: $err");
        if (mounted) setState(() => isSpeaking = false);
      }
    }
  }

  void _finishMedicationVoiceFlowToFallback(MedicationReminderItem reminder) {
    _medicationListenTimeoutTimer?.cancel();
    _medicationListenTimeoutTimer = null;
    _medicationSttErrorHandler = null;
    ProactiveCareService.instance.markReminderDelivered(reminder.reminderId);
    if (!mounted) return;
    setState(() {
      _isDeliveringMedicationVoiceFlow = false;
      _awaitingVoiceConfirmationReminder = null;
      _fallbackReminder = reminder;
    });
    Future.delayed(const Duration(milliseconds: 500), () {
      if (mounted && !isSpeaking && !isListening && !isThinking) {
        MedicationReminderService.instance.processNextPendingReminder();
      }
    });
  }

  void _completeMedicationVoiceFlow() {
    _medicationListenTimeoutTimer?.cancel();
    _medicationListenTimeoutTimer = null;
    if (!mounted) return;
    setState(() {
      _isDeliveringMedicationVoiceFlow = false;
      _awaitingVoiceConfirmationReminder = null;
      _fallbackReminder = null;
    });
    Future.delayed(const Duration(milliseconds: 500), () {
      if (mounted && !isSpeaking && !isListening && !isThinking) {
        MedicationReminderService.instance.processNextPendingReminder();
      }
    });
  }

  Future<void> _startMedicationVoiceListening(
    MedicationReminderItem reminder,
  ) async {
    if (!mounted || !_isForegroundReady) {
      _finishMedicationVoiceFlowToFallback(reminder);
      return;
    }

    if (isSpeaking) {
      await stopSpeaking();
    }

    if (!speechEnabled || !speechToText.isAvailable) {
      final ok = await initSpeech();
      if (!ok || !mounted || !_isForegroundReady) {
        debugPrint("[MedicationReminder] STT unavailable; enabling non-blocking fallback");
        _finishMedicationVoiceFlowToFallback(reminder);
        return;
      }
    }

    try {
      if (speechToText.isListening) {
        await speechToText.cancel();
      }
    } catch (_) {}

    bool handledResult = false;
    _medicationListenTimeoutTimer?.cancel();
    _medicationListenTimeoutTimer = Timer(const Duration(seconds: 16), () async {
      if (handledResult || !mounted) return;
      handledResult = true;
      _medicationSttErrorHandler = null;
      try {
        await speechToText.stop();
      } catch (_) {}
      if (mounted) setState(() => isListening = false);
      await _handleMedicationVoiceTranscript(
        reminder,
        messageController.text.trim(),
        timedOut: true,
      );
    });

    _medicationSttErrorHandler = (errMsg) async {
      if (handledResult || !mounted) return;
      handledResult = true;
      _medicationListenTimeoutTimer?.cancel();
      _medicationSttErrorHandler = null;
      await _handleMedicationVoiceTranscript(
        reminder,
        messageController.text.trim(),
        timedOut: true,
      );
    };

    try {
      if (mounted) {
        setState(() {
          isListening = true;
        });
      }
      messageController.clear();

      final options = stt.SpeechListenOptions(
        listenMode: kIsWeb ? stt.ListenMode.confirmation : stt.ListenMode.dictation,
        pauseFor: const Duration(seconds: 3),
        listenFor: const Duration(seconds: 15),
        partialResults: true,
        localeId: speechLocaleId,
        cancelOnError: true,
      );

      await speechToText.listen(
        onResult: (result) async {
          if (!mounted || handledResult) return;
          setState(() {
            messageController.text = result.recognizedWords;
          });
          if (result.finalResult) {
            handledResult = true;
            _medicationListenTimeoutTimer?.cancel();
            _medicationSttErrorHandler = null;
            try {
              await speechToText.stop();
            } catch (_) {}
            if (mounted) setState(() => isListening = false);
            await _handleMedicationVoiceTranscript(
              reminder,
              result.recognizedWords.trim(),
            );
          }
        },
        listenOptions: options,
      );
    } catch (e) {
      debugPrint("[MedicationReminder] Automatic STT listen failed: $e");
      if (!handledResult) {
        handledResult = true;
        _medicationListenTimeoutTimer?.cancel();
        _medicationSttErrorHandler = null;
        if (mounted) setState(() => isListening = false);
        _finishMedicationVoiceFlowToFallback(reminder);
      }
    }
  }

  Future<void> _handleMedicationVoiceTranscript(
    MedicationReminderItem reminder,
    String transcript, {
    bool timedOut = false,
  }) async {
    _medicationListenTimeoutTimer?.cancel();
    if (!mounted) return;

    // 1. Silence / empty response: NEVER assume medication was taken!
    if (transcript.isEmpty) {
      debugPrint(
          "[MedicationReminder] Empty/silent response for ${reminder.medicineName} (timedOut: $timedOut); leaving unacknowledged.");
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            backgroundColor: Color(0xFF4D8F80),
            duration: Duration(seconds: 4),
            content: Text(
              "പ്രതികരണം കേൾക്കാൻ കഴിഞ്ഞില്ല. മരുന്ന് കഴിച്ചോ എന്ന് പറയാൻ താഴെ മൈക്കിൽ തൊടാം.",
              style: TextStyle(fontSize: 15),
            ),
          ),
        );
      }
      _finishMedicationVoiceFlowToFallback(reminder);
      return;
    }

    messageController.clear();

    // 2. Check local rule-based Malayalam intent + snooze duration first
    final proactiveAck = await ProactiveCareService.instance.processSpeechInput(
      elderId: elderId,
      userSpeech: transcript,
      explicitReminder: reminder,
      token: token,
      baseUrl: baseUrl,
    );

    if (proactiveAck != null) {
      final userMsg = ChatMessage(
        elderId: elderId,
        sessionId: sessionId,
        text: transcript,
        isUser: true,
        timestamp: DateTime.now(),
        syncStatus: 'pending',
        interactionSource: 'voice',
      );
      await LocalStorageService.saveChatMessage(
        id: userMsg.id,
        elderId: elderId,
        sessionId: sessionId,
        role: 'user',
        text: userMsg.text,
        timestamp: userMsg.timestamp,
        metadata: const {
          'interaction_type': 'system_initiated',
          'interaction_source': 'voice',
        },
        syncStatus: 'pending',
      );

      final replyText = proactiveAck['response']?.toString() ??
          "ശരി, ഞാൻ കുറിച്ചു വെച്ചിട്ടുണ്ട്.";
      final botMsg = ChatMessage(
        elderId: elderId,
        sessionId: sessionId,
        text: replyText,
        isUser: false,
        timestamp: DateTime.now(),
        syncStatus: 'synced',
        interactionSource: 'proactive_reminder',
      );
      await LocalStorageService.saveChatMessage(
        id: botMsg.id,
        elderId: elderId,
        sessionId: sessionId,
        role: 'assistant',
        text: replyText,
        timestamp: botMsg.timestamp,
        metadata: const {
          'interaction_type': 'system_initiated',
          'interaction_source': 'proactive_reminder',
        },
        syncStatus: 'synced',
      );

      if (mounted) {
        setState(() {
          messages.add(userMsg);
          messages.add(botMsg);
        });
        scrollToBottom();
        await playSpeech(replyText, waitForCompletion: true);
      }
      _completeMedicationVoiceFlow();
      return;
    }

    // 3. Ambiguous / unclear or ordinary conversation:
    // Reuse existing backend LLM disambiguation via /chat when online,
    // or ask elder to repeat once if unclear without assuming 'taken'.
    if (token.isNotEmpty) {
      await sendMessage(
        explicitText: transcript,
        interactionSource: 'voice',
        pendingReminder: reminder,
      );
      if (!mounted) return;

      // Check if /chat resolved the reminder or marked it ambiguous
      final updatedHist =
          await LocalStorageService.getReminderHistoryItem(reminder.reminderId);
      final isStillUnack = updatedHist == null ||
          updatedHist['adherence_status'] == 'not_acknowledged';
      if (!isStillUnack) {
        _completeMedicationVoiceFlow();
        return;
      }
    }

    // Ask elder to repeat once if unclear, otherwise fall back non-blockingly
    if (_medicationClarificationAttempts < 1 && _isForegroundReady) {
      _medicationClarificationAttempts++;
      const repeatPrompt =
          "ക്ഷമിക്കണം, എനിക്ക് വ്യക്തമായി മനസ്സിലായില്ല. മരുന്ന് കഴിച്ചോ, കഴിച്ചില്ലേ, അതോ പിന്നീട് ഓർമ്മിപ്പിക്കണോ എന്ന് ഒരിക്കൽ കൂടി പറയാമോ?";
      await _speakReminderPrompt(repeatPrompt, waitForCompletion: true);
      if (mounted && _isForegroundReady) {
        await _startMedicationVoiceListening(reminder);
        return;
      }
    }

    _finishMedicationVoiceFlowToFallback(reminder);
  }

  Future<void> _handleMedicationResponse(
    MedicationReminderItem reminder,
    String response, {
    int? snoozeMinutes,
  }) async {
    ProactiveCareService.instance.clearActiveReminder();
    await MedicationReminderService.instance.recordAdherenceResponse(
      elderId: elderId,
      item: reminder,
      response: response,
      snoozeMinutes: snoozeMinutes,
      token: token,
      baseUrl: baseUrl,
    );

    if (response == 'taken') {
      const confirmationSpeech = "മിടുക്കൻ! മരുന്ന് കഴിച്ച വിവരം ഞാൻ കുറിച്ചു വെച്ചിട്ടുണ്ട്.";
      await playSpeech(confirmationSpeech, waitForCompletion: true);
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            backgroundColor: const Color(0xFF2E7D32),
            content: Row(
              children: [
                const Icon(Icons.check_circle, color: Colors.white),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    "${reminder.medicineName} കഴിച്ചു എന്ന് രേഖപ്പെടുത്തി.",
                    style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
                  ),
                ),
              ],
            ),
          ),
        );
      }
    } else if (response == 'snoozed' || response == 'remind_later') {
      final mins = snoozeMinutes ?? MedicationReminderService.defaultSnoozeMinutes;
      final snoozeSpeech = "ശരി, ഞാൻ $mins മിനിറ്റ് കഴിഞ്ഞ് വീണ്ടും ഓർമ്മിപ്പിക്കാം.";
      await playSpeech(snoozeSpeech, waitForCompletion: true);
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            backgroundColor: const Color(0xFFEF6C00),
            content: Row(
              children: [
                const Icon(Icons.access_time, color: Colors.white),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    "$mins മിനിറ്റിനുള്ളിൽ വീണ്ടും ഓർമ്മിപ്പിക്കും.",
                    style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
                  ),
                ),
              ],
            ),
          ),
        );
      }
    } else {
      const skippedSpeech =
          "ശരി, ഞാൻ ഇത് കുറിച്ചു വെച്ചിട്ടുണ്ട്. നിർദേശിച്ച അളവിൽ സമയമാകുമ്പോൾ കഴിക്കാൻ ശ്രദ്ധിക്കണേ. ഒരിക്കലും അധിക ഡോസ് കഴിക്കരുത്.";
      await playSpeech(skippedSpeech, waitForCompletion: true);
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            backgroundColor: const Color(0xFFC62828),
            content: Row(
              children: [
                const Icon(Icons.cancel, color: Colors.white),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    "${reminder.medicineName} കഴിച്ചില്ല എന്ന് കുറിച്ചു വെച്ചു.",
                    style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
                  ),
                ),
              ],
            ),
          ),
        );
      }
    }

    _completeMedicationVoiceFlow();
  }

  void _showMedicationsSheet() {
    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) {
        return StatefulBuilder(
          builder: (context, setSheetState) {
            return Container(
              height: MediaQuery.of(context).size.height * 0.85,
              decoration: const BoxDecoration(
                color: Color(0xFFF4F8F6),
                borderRadius: BorderRadius.vertical(top: Radius.circular(28)),
              ),
              child: Column(
                children: [
                  Container(
                    margin: const EdgeInsets.symmetric(vertical: 12),
                    width: 44,
                    height: 5,
                    decoration: BoxDecoration(
                      color: Colors.black26,
                      borderRadius: BorderRadius.circular(3),
                    ),
                  ),
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 6),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        const Row(
                          children: [
                            Icon(Icons.medication_rounded, color: Color(0xFF00796B), size: 26),
                            SizedBox(width: 8),
                            Text(
                              "മരുന്നുകൾ (Medications)",
                              style: TextStyle(
                                fontSize: 20,
                                fontWeight: FontWeight.bold,
                                color: Color(0xFF315D54),
                              ),
                            ),
                          ],
                        ),
                        Row(
                          children: [
                            IconButton(
                              icon: const Icon(Icons.add_circle, color: Color(0xFF00796B), size: 28),
                              tooltip: "മരുന്ന് ചേർക്കുക",
                              onPressed: () {
                                Navigator.of(ctx).pop();
                                _showAddMedicationDialog();
                              },
                            ),
                            IconButton(
                              icon: const Icon(Icons.close, color: Color(0xFF315D54)),
                              onPressed: () => Navigator.of(ctx).pop(),
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                  const Divider(height: 1),
                  Expanded(
                    child: activeMedications.isEmpty
                        ? const Center(
                            child: Text(
                              "മരുന്നുകൾ ഒന്നും ചേർത്തിട്ടില്ല.",
                              style: TextStyle(fontSize: 16, color: Colors.black45),
                            ),
                          )
                        : ListView.builder(
                            padding: const EdgeInsets.all(16),
                            itemCount: activeMedications.length,
                            itemBuilder: (context, index) {
                              final med = activeMedications[index];
                              final medId = med['id']?.toString() ?? '';
                              final name = med['name']?.toString() ?? '';
                              final dosage = med['dosage']?.toString() ?? '';
                              final instructions = med['instructions']?.toString() ?? '';
                              final schedules = med['schedules'] as List<dynamic>? ?? [];

                              final scheduleTimes = schedules.map((s) {
                                if (s is Map) {
                                  return s['time'] ?? s['time_of_day'] ?? '';
                                }
                                return s.toString();
                              }).where((t) => t.isNotEmpty).join(', ');

                              return Card(
                                margin: const EdgeInsets.symmetric(vertical: 8),
                                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                                elevation: 2,
                                child: Padding(
                                  padding: const EdgeInsets.all(16),
                                  child: Column(
                                    crossAxisAlignment: CrossAxisAlignment.start,
                                    children: [
                                      Row(
                                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                                        children: [
                                          Expanded(
                                            child: Text(
                                              name,
                                              style: const TextStyle(
                                                fontSize: 19,
                                                fontWeight: FontWeight.bold,
                                                color: Color(0xFF1E3833),
                                              ),
                                            ),
                                          ),
                                          Container(
                                            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                                            decoration: BoxDecoration(
                                              color: const Color(0xFFE0F2F1),
                                              borderRadius: BorderRadius.circular(12),
                                            ),
                                            child: Text(
                                              dosage,
                                              style: const TextStyle(
                                                fontWeight: FontWeight.bold,
                                                color: Color(0xFF00796B),
                                              ),
                                            ),
                                          ),
                                        ],
                                      ),
                                      const SizedBox(height: 8),
                                      Row(
                                        children: [
                                          const Icon(Icons.access_time, size: 16, color: Color(0xFF00796B)),
                                          const SizedBox(width: 6),
                                          Expanded(
                                            child: Text(
                                              "സമയങ്ങൾ: $scheduleTimes",
                                              style: const TextStyle(fontSize: 14, color: Colors.black87),
                                            ),
                                          ),
                                        ],
                                      ),
                                      if (instructions.isNotEmpty) ...[
                                        const SizedBox(height: 4),
                                        Row(
                                          children: [
                                            const Icon(Icons.info_outline, size: 16, color: Color(0xFFE65100)),
                                            const SizedBox(width: 6),
                                            Expanded(
                                              child: Text(
                                                instructions,
                                                style: const TextStyle(fontSize: 13, color: Color(0xFFE65100)),
                                              ),
                                            ),
                                          ],
                                        ),
                                      ],
                                      const SizedBox(height: 12),
                                      Row(
                                        mainAxisAlignment: MainAxisAlignment.end,
                                        children: [
                                          IconButton(
                                            icon: const Icon(Icons.edit_outlined, size: 20, color: Color(0xFF00796B)),
                                            tooltip: "മാറ്റുക (Edit)",
                                            onPressed: () {
                                              Navigator.of(ctx).pop();
                                              _showEditMedicationDialog(med);
                                            },
                                          ),
                                          IconButton(
                                            icon: const Icon(Icons.delete_outline, size: 20, color: Colors.redAccent),
                                            tooltip: "ഒഴിവാക്കുക (Delete)",
                                            onPressed: () {
                                              Navigator.of(ctx).pop();
                                              _confirmDeleteMedication(medId, name);
                                            },
                                          ),
                                          const SizedBox(width: 4),
                                          OutlinedButton.icon(
                                            icon: const Icon(Icons.volume_up, size: 18),
                                            label: const Text("ഓർമ്മപ്പെടുത്തൽ (Test)"),
                                            style: OutlinedButton.styleFrom(
                                              foregroundColor: const Color(0xFF00796B),
                                              side: const BorderSide(color: Color(0xFF80CBC4)),
                                            ),
                                            onPressed: () {
                                              Navigator.of(ctx).pop();
                                              final reminder = MedicationReminderItem(
                                                medicationId: medId,
                                                medicineName: name,
                                                dosage: dosage,
                                                scheduledTime: scheduleTimes.isNotEmpty ? scheduleTimes.split(',').first.trim() : 'ഇപ്പോൾ',
                                                instructions: instructions,
                                              );
                                              _handleForegroundReminder(reminder);
                                            },
                                          ),
                                        ],
                                      ),
                                    ],
                                  ),
                                ),
                              );
                            },
                          ),
                  ),
                ],
              ),
            );
          },
        );
      },
    );
  }

  void _showAddMedicationDialog() {
    final nameCtrl = TextEditingController();
    final dosageCtrl = TextEditingController();
    final timeCtrl = TextEditingController(text: "08:00 AM");
    final instrCtrl = TextEditingController(text: "ഭക്ഷണത്തിന് ശേഷം");

    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: Colors.white,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
        title: const Row(
          children: [
            Icon(Icons.add_circle, color: Color(0xFF00796B)),
            SizedBox(width: 8),
            Text("മരുന്ന് ചേർക്കുക\n(Add Medication)", style: TextStyle(fontSize: 18, fontWeight: FontWeight.bold)),
          ],
        ),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                controller: nameCtrl,
                decoration: const InputDecoration(labelText: "മരുന്നിന്റെ പേര് (Medicine Name)", hintText: "e.g. Paracetamol"),
              ),
              TextField(
                controller: dosageCtrl,
                decoration: const InputDecoration(labelText: "അളവ് (Dosage)", hintText: "e.g. 500 mg - 1 tablet"),
              ),
              TextField(
                controller: timeCtrl,
                decoration: const InputDecoration(labelText: "സമയം (Time e.g. 08:00 AM / 20:00)"),
              ),
              TextField(
                controller: instrCtrl,
                decoration: const InputDecoration(labelText: "നിർദ്ദേശങ്ങൾ (Instructions)"),
              ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(),
            child: const Text("റദ്ദാക്കുക (Cancel)"),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: const Color(0xFF00796B),
              foregroundColor: Colors.white,
            ),
            onPressed: () async {
              if (nameCtrl.text.trim().isEmpty) return;
              final newMed = {
                'id': 'med_${elderId}_${DateTime.now().millisecondsSinceEpoch}',
                'elder_id': elderId,
                'name': nameCtrl.text.trim(),
                'dosage': dosageCtrl.text.trim().isNotEmpty ? dosageCtrl.text.trim() : '1 dose',
                'schedules': [
                  {'time': timeCtrl.text.trim(), 'time_of_day': timeCtrl.text.trim(), 'dose': dosageCtrl.text.trim()}
                ],
                'instructions': instrCtrl.text.trim(),
                'is_active': 1,
                'prescribed_by': 'Authorized Care Provider',
                'created_at': DateTime.now().toUtc().toIso8601String(),
                'updated_at': DateTime.now().toUtc().toIso8601String(),
              };

              await LocalStorageService.saveSingleMedication(newMed);

              // Upload to backend if token is available
              if (token.isNotEmpty) {
                try {
                  await http.post(
                    Uri.parse('$baseUrl/api/elders/$elderId/medications'),
                    headers: {
                      'Content-Type': 'application/json',
                      'Authorization': 'Bearer $token',
                    },
                    body: jsonEncode(newMed),
                  ).timeout(const Duration(seconds: 5));
                } catch (e) {
                  debugPrint('Remote add medication upload warning: $e');
                }
              }

              if (ctx.mounted) {
                Navigator.of(ctx).pop();
              }
              await _loadAndSyncMedications();
            },
            child: const Text("സേവ് ചെയ്യുക (Save)"),
          ),
        ],
      ),
    );
  }

  void _showEditMedicationDialog(Map<String, dynamic> med) {
    final medId = med['id']?.toString() ?? '';
    final nameCtrl = TextEditingController(text: med['name']?.toString() ?? '');
    final dosageCtrl = TextEditingController(text: med['dosage']?.toString() ?? '');
    final schedules = med['schedules'] as List<dynamic>? ?? [];
    final existingTimes = schedules.map((s) {
      if (s is Map) return s['time'] ?? s['time_of_day'] ?? '';
      return s.toString();
    }).where((t) => t.isNotEmpty).join(', ');
    final timeCtrl = TextEditingController(text: existingTimes.isNotEmpty ? existingTimes : '08:00 AM');
    final instrCtrl = TextEditingController(text: med['instructions']?.toString() ?? 'ഭക്ഷണത്തിന് ശേഷം');

    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: Colors.white,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
        title: const Row(
          children: [
            Icon(Icons.edit_note, color: Color(0xFF00796B)),
            SizedBox(width: 8),
            Text("മരുന്ന് തിരുത്തുക\n(Edit Medication)", style: TextStyle(fontSize: 18, fontWeight: FontWeight.bold)),
          ],
        ),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                controller: nameCtrl,
                decoration: const InputDecoration(labelText: "മരുന്നിന്റെ പേര് (Medicine Name)"),
              ),
              TextField(
                controller: dosageCtrl,
                decoration: const InputDecoration(labelText: "അളവ് (Dosage)"),
              ),
              TextField(
                controller: timeCtrl,
                decoration: const InputDecoration(labelText: "സമയം (Time e.g. 08:00 AM / 20:00)"),
              ),
              TextField(
                controller: instrCtrl,
                decoration: const InputDecoration(labelText: "നിർദ്ദേശങ്ങൾ (Instructions)"),
              ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(),
            child: const Text("റദ്ദാക്കുക (Cancel)"),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: const Color(0xFF00796B),
              foregroundColor: Colors.white,
            ),
            onPressed: () async {
              if (nameCtrl.text.trim().isEmpty) return;
              final times = timeCtrl.text.trim().split(',').map((t) => t.trim()).where((t) => t.isNotEmpty).toList();
              final updatedSchedules = times.map((t) => {
                'time': t,
                'time_of_day': t,
                'dose': dosageCtrl.text.trim().isNotEmpty ? dosageCtrl.text.trim() : '1 dose',
              }).toList();

              final updatedMed = Map<String, dynamic>.from(med);
              updatedMed['name'] = nameCtrl.text.trim();
              updatedMed['dosage'] = dosageCtrl.text.trim().isNotEmpty ? dosageCtrl.text.trim() : '1 dose';
              updatedMed['schedules'] = updatedSchedules;
              updatedMed['instructions'] = instrCtrl.text.trim();
              updatedMed['updated_at'] = DateTime.now().toUtc().toIso8601String();

              await LocalStorageService.saveSingleMedication(updatedMed);

              // Try remote sync if token available
              if (token.isNotEmpty) {
                try {
                  await http.put(
                    Uri.parse('$baseUrl/api/elders/$elderId/medications/$medId'),
                    headers: {
                      'Content-Type': 'application/json',
                      'Authorization': 'Bearer $token',
                    },
                    body: jsonEncode(updatedMed),
                  ).timeout(const Duration(seconds: 4));
                } catch (e) {
                  debugPrint('Remote update medication warning: $e');
                }
              }

              if (ctx.mounted) {
                Navigator.of(ctx).pop();
              }
              await _loadAndSyncMedications();
            },
            child: const Text("മാറ്റങ്ങൾ വരുത്തുക (Update)"),
          ),
        ],
      ),
    );
  }

  void _confirmDeleteMedication(String medId, String medName) {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: Colors.white,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
        title: const Row(
          children: [
            Icon(Icons.delete_forever, color: Colors.redAccent),
            SizedBox(width: 8),
            Text("മരുന്ന് നീക്കം ചെയ്യണോ?\n(Delete Medication?)", style: TextStyle(fontSize: 17, fontWeight: FontWeight.bold)),
          ],
        ),
        content: Text(
          "$medName മരുന്നുകളുടെ പട്ടികയിൽ നിന്ന് ഒഴിവാക്കപ്പെടും. തുടർന്ന് ഓർമ്മപ്പെടുത്തലുകൾ ഉണ്ടാകില്ല.\n(This medicine will be removed from your schedule.)",
          style: const TextStyle(fontSize: 14),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(),
            child: const Text("റദ്ദാക്കുക (Cancel)"),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: Colors.redAccent,
              foregroundColor: Colors.white,
            ),
            onPressed: () async {
              await LocalStorageService.deleteMedication(elderId, medId);

              // Try remote delete if token available
              if (token.isNotEmpty) {
                try {
                  await http.delete(
                    Uri.parse('$baseUrl/api/elders/$elderId/medications/$medId'),
                    headers: {'Authorization': 'Bearer $token'},
                  ).timeout(const Duration(seconds: 4));
                } catch (e) {
                  debugPrint('Remote delete medication warning: $e');
                }
              }

              if (ctx.mounted) {
                Navigator.of(ctx).pop();
              }
              await _loadAndSyncMedications();
            },
            child: const Text("ഒഴിവാക്കുക (Delete)"),
          ),
        ],
      ),
    );
  }

  // ==========================================================
  // INIT
  // ==========================================================

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    sessionId = "session_${DateTime.now().millisecondsSinceEpoch}";
    _loadLocalHistory();

    // Robot breathing and floating animation
    robotController = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 1800),
    )..repeat(reverse: true);

    // Speaking visualizer animation - only runs when sound is actively playing
    speakingWaveController = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 800),
    );

    setupAudioAndTTS();
    initSpeech();
    _initMedicationReminders();
    _retryPendingEmergencyAlerts();
  }

  // ==========================================================
  // AUDIO & TTS SETUP
  // ==========================================================

  Future<void> setupAudioAndTTS() async {
    if (widget.testPlaySpeechOverride != null) {
      return;
    }

    // 1. AudioPlayer listeners for backend TTS streaming with animation sync
    audioPlayer.onPlayerStateChanged.listen((state) {
      if (!mounted) return;
      if (state == PlayerState.playing) {
        if (!isSpeaking) {
          setState(() => isSpeaking = true);
        }
        if (!speakingWaveController.isAnimating) {
          speakingWaveController.repeat();
        }
      } else if (state == PlayerState.completed ||
          state == PlayerState.stopped ||
          state == PlayerState.paused) {
        if (isSpeaking) {
          setState(() => isSpeaking = false);
        }
        if (speakingWaveController.isAnimating) {
          speakingWaveController.stop();
          speakingWaveController.reset();
        }
        if (state == PlayerState.completed || state == PlayerState.stopped) {
          _completeActiveSpeech();
        }
      }
    });

    audioPlayer.onPlayerComplete.listen((_) {
      if (!mounted) return;
      if (isSpeaking) {
        setState(() => isSpeaking = false);
      }
      speakingWaveController.stop();
      speakingWaveController.reset();
      _completeActiveSpeech();

      // Drain any pending medication reminders without interrupting
      Future.delayed(const Duration(milliseconds: 350), () {
        if (mounted &&
            !isSpeaking &&
            !isListening &&
            !isThinking &&
            !_isDeliveringMedicationVoiceFlow &&
            _awaitingVoiceConfirmationReminder == null) {
          MedicationReminderService.instance.processNextPendingReminder();
        }
      });
    });

    // Slight speedup for lively, friendly rhythm
    try {
      await audioPlayer.setPlaybackRate(1.04);
    } catch (_) {}

    // 2. Offline FlutterTts fallback setup - youthful little-boy pitch & pace
    try {
      await flutterTts.setLanguage("ml-IN");
      await flutterTts.setSpeechRate(0.48); // Natural, lively pace
      await flutterTts.setPitch(1.30); // Sweet, higher youthful little-boy tone
      await flutterTts.setVolume(1.0);

      flutterTts.setStartHandler(() {
        if (!mounted) return;
        setState(() => isSpeaking = true);
        if (!speakingWaveController.isAnimating) {
          speakingWaveController.repeat();
        }
      });

      flutterTts.setCompletionHandler(() {
        if (!mounted) return;
        setState(() => isSpeaking = false);
        speakingWaveController.stop();
        speakingWaveController.reset();
        _completeActiveSpeech();

        // Drain any pending medication reminders without interrupting
        Future.delayed(const Duration(milliseconds: 350), () {
          if (mounted &&
              !isSpeaking &&
              !isListening &&
              !isThinking &&
              !_isDeliveringMedicationVoiceFlow &&
              _awaitingVoiceConfirmationReminder == null) {
            MedicationReminderService.instance.processNextPendingReminder();
          }
        });
      });

      flutterTts.setCancelHandler(() {
        if (!mounted) return;
        setState(() => isSpeaking = false);
        speakingWaveController.stop();
        speakingWaveController.reset();
        _completeActiveSpeech();
      });

      flutterTts.setErrorHandler((msg) {
        debugPrint("TTS fallback error: $msg");
        if (!mounted) return;
        setState(() => isSpeaking = false);
        speakingWaveController.stop();
        speakingWaveController.reset();
        _completeActiveSpeech();
      });
    } catch (e) {
      debugPrint("TTS setup exception: $e");
    }
  }

  // ==========================================================
  // SPEECH TO TEXT SETUP (VOICE SPEAKING INPUT)
  // ==========================================================

  bool _isInitializingSpeech = false;

  /// Resolves the most suitable speech recognition locale supported by the host platform/browser.
  /// Prioritizes Malayalam (ml-IN / ml_IN), then Indian English (en-IN), then system default.
  Future<String?> _resolveBestSpeechLocale() async {
    try {
      final locales = await speechToText.locales();
      debugPrint('[STT] Available locales reported: ${locales.length}');
      if (locales.isNotEmpty) {
        // 1. Prioritize Malayalam
        final ml = locales.where((l) {
          final id = l.localeId.toLowerCase().replaceAll('_', '-');
          final name = l.name.toLowerCase();
          return id.startsWith('ml') || name.contains('malayalam');
        }).firstOrNull;
        if (ml != null) {
          debugPrint('[STT] Selected Malayalam locale: ${ml.localeId} (${ml.name})');
          return ml.localeId;
        }

        // 2. Prioritize Indian English
        final enIn = locales.where((l) {
          final id = l.localeId.toLowerCase().replaceAll('_', '-');
          return id.startsWith('en-in');
        }).firstOrNull;
        if (enIn != null) {
          debugPrint('[STT] Fallback to Indian English locale: ${enIn.localeId}');
          return enIn.localeId;
        }

        // 3. Fallback to any English locale
        final en = locales
            .where((l) => l.localeId.toLowerCase().startsWith('en'))
            .firstOrNull;
        if (en != null) {
          debugPrint('[STT] Fallback to English locale: ${en.localeId}');
          return en.localeId;
        }

        return locales.first.localeId;
      }

      // If locales list is empty (common in Web/Windows before warm-up), check systemLocale
      final sys = await speechToText.systemLocale();
      if (sys != null && sys.localeId.isNotEmpty) {
        debugPrint('[STT] Using system locale: ${sys.localeId}');
        return sys.localeId;
      }
    } catch (e) {
      debugPrint('[STT] Error resolving locale: $e');
    }

    // Default recommendation: hyphenated BCP-47 for Web, underscore for Android
    return kIsWeb ? 'ml-IN' : 'ml_IN';
  }

  /// Initialize speech recognition with error and status handlers.
  Future<bool> initSpeech() async {
    if (_isInitializingSpeech) return speechEnabled;
    _isInitializingSpeech = true;
    try {
      debugPrint('[STT] Initializing speech engine...');

      final options = <stt.SpeechConfigOption>[];
      if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
        options.add(stt.SpeechToText.androidNoBluetooth);
      }

      final available = await speechToText.initialize(
        onError: (errorNotification) {
          debugPrint('[STT] Error event: ${errorNotification.errorMsg} (permanent: ${errorNotification.permanent})');
          if (mounted) {
            setState(() => isListening = false);
            if (_medicationSttErrorHandler != null) {
              _medicationSttErrorHandler!(errorNotification.errorMsg);
            } else {
              _handleSpeechError(errorNotification.errorMsg);
            }
          }
        },
        onStatus: (status) {
          debugPrint('[STT] Status: $status');
          if (status == 'listening') {
            if (mounted && !isListening) {
              setState(() => isListening = true);
            }
          } else if (status == 'done' || status == 'notListening' || status == 'doneNoResult') {
            if (mounted && isListening) {
              setState(() => isListening = false);
              if (_medicationSttErrorHandler != null) {
                _medicationSttErrorHandler!(status);
              } else {
                _finishVoiceInputAndSend();
              }
            }
          }
        },
        debugLogging: kDebugMode,
        options: options,
      );

      if (available) {
        final resolvedLocale = await _resolveBestSpeechLocale();
        if (mounted) {
          setState(() {
            speechEnabled = true;
            speechLocaleId = resolvedLocale ?? (kIsWeb ? 'ml-IN' : 'ml_IN');
          });
        }
        debugPrint('[STT] Initialized successfully. Active locale: $speechLocaleId');
        return true;
      } else {
        if (mounted) {
          setState(() {
            speechEnabled = false;
          });
        }
        debugPrint('[STT] Speech recognition not available on current device/environment.');
        return false;
      }
    } catch (e) {
      debugPrint('[STT] Exception during initSpeech: $e');
      if (mounted) {
        setState(() {
          speechEnabled = false;
        });
      }
      return false;
    } finally {
      _isInitializingSpeech = false;
    }
  }

  DateTime? _lastSpeechErrorTime;

  /// Handles speech errors gracefully with helpful notifications for elders.
  void _handleSpeechError(String errorMsg) {
    if (!mounted) return;
    final now = DateTime.now();
    if (_lastSpeechErrorTime != null && now.difference(_lastSpeechErrorTime!).inMilliseconds < 2500) {
      return; // Suppress rapid repeated error notifications
    }
    _lastSpeechErrorTime = now;

    final lower = errorMsg.toLowerCase();

    // Normal silence timeouts / no speech detected / benign aborts
    if (lower.contains('no_match') ||
        lower.contains('speech_timeout') ||
        lower.contains('no-speech') ||
        lower.contains('aborted') ||
        lower.contains('already started') ||
        lower.contains('invalidstateerror')) {
      final text = messageController.text.trim();
      if (text.isEmpty &&
          !lower.contains('aborted') &&
          !lower.contains('already started') &&
          !lower.contains('invalidstateerror')) {
        ScaffoldMessenger.of(context).clearSnackBars();
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text(
              "ശബ്ദം കേൾക്കാൻ കഴിഞ്ഞില്ല. മൈക്ക് ബട്ടൺ തൊട്ട് വീണ്ടും സംസാരിക്കൂ. (Could not hear speech. Please tap mic and speak again.)",
              style: TextStyle(fontSize: 14),
            ),
            backgroundColor: Color(0xFF4D8F80),
            duration: Duration(seconds: 3),
          ),
        );
      }
      return;
    }

    ScaffoldMessenger.of(context).clearSnackBars();

    if (lower.contains('service-not-allowed')) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: const Text(
            "ബ്രൗസറിലെ സ്പീച്ച് റെക്കഗ്നിഷൻ സർവീസ് ലഭ്യമല്ല (Browser speech recognition service blocked/unavailable). താഴെയുള്ള ടെക്സ്റ്റ് ബോക്സിൽ ടൈപ്പ് ചെയ്തും സംസാരിക്കാം.",
            style: TextStyle(fontSize: 14),
          ),
          backgroundColor: const Color(0xFFD32F2F),
          duration: const Duration(seconds: 4),
          action: SnackBarAction(
            label: "ശരി",
            textColor: Colors.white,
            onPressed: () {},
          ),
        ),
      );
      return;
    }

    if (lower.contains('audio-capture')) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            "മൈക്രോഫോൺ കണക്ട് ചെയ്യാൻ കഴിഞ്ഞില്ല. മൈക്ക് മറ്റ് ആപ്പുകൾ ഉപയോഗിക്കുകയാണോ എന്ന് പരിശോധിക്കുക.",
            style: TextStyle(fontSize: 14),
          ),
          backgroundColor: Color(0xFFD32F2F),
          duration: Duration(seconds: 4),
        ),
      );
      return;
    }

    if (lower.contains('permission') || lower.contains('not-allowed')) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            kIsWeb
                ? "മൈക്രോഫോൺ കണക്ട് ചെയ്യാൻ കഴിഞ്ഞില്ല ($errorMsg). ബ്രൗസറിൽ Permission നൽകിയിട്ടുണ്ടെങ്കിൽ Windows Settings > Privacy > Microphone 'On' ആണെന്നും മറ്റ് ആപ്പുകൾ മൈക്ക് ഉപയോഗിക്കുന്നില്ലെന്നും ഉറപ്പാക്കുക."
                : "മൈക്രോഫോൺ അനുമതി ആവശ്യമാണ് ($errorMsg). Settings-ൽ ElderCare ആപ്പിന് Microphone അനുമതി നൽകുക.",
            style: const TextStyle(fontSize: 14),
          ),
          backgroundColor: const Color(0xFFD32F2F),
          duration: const Duration(seconds: 4),
          action: SnackBarAction(
            label: "ശരി",
            textColor: Colors.white,
            onPressed: () {},
          ),
        ),
      );
      return;
    }

    if (lower.contains('network')) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            "വോയിസ് തിരിച്ചറിയാൻ ഇന്റർനെറ്റ് കണക്ഷൻ ആവശ്യമാണ്. കണക്ഷൻ പരിശോധിക്കുക.",
            style: TextStyle(fontSize: 14),
          ),
          backgroundColor: Color(0xFFE57373),
          duration: Duration(seconds: 4),
        ),
      );
      return;
    }

    if (lower.contains('language')) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            "ഭാഷാ പിന്തുണ ലഭ്യമല്ല ($errorMsg). സിസ്റ്റം ഡിഫോൾട്ട് ഭാഷയിൽ പ്രവർത്തിക്കുന്നു.",
            style: const TextStyle(fontSize: 14),
          ),
          backgroundColor: const Color(0xFF4D8F80),
          duration: const Duration(seconds: 4),
        ),
      );
      return;
    }

    debugPrint('[STT] Unhandled speech error: $errorMsg');
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          "വോയിസ് ഇൻപുട്ട് താൽക്കാലികമായി ലഭ്യമല്ല ($errorMsg). എഴുതി സന്ദേശങ്ങൾ അയക്കാം.",
          style: const TextStyle(fontSize: 14),
        ),
        backgroundColor: const Color(0xFF4D8F80),
        duration: const Duration(seconds: 3),
      ),
    );
  }

  // Safe submission of voice input that prevents duplicate sends
  void _finishVoiceInputAndSend() {
    if (isSubmittingVoice || _isDeliveringMedicationVoiceFlow) return;
    final text = messageController.text.trim();
    if (text.isNotEmpty && !isThinking) {
      isSubmittingVoice = true;
      sendMessage(interactionSource: 'voice').whenComplete(() {
        if (mounted) {
          setState(() {
            isSubmittingVoice = false;
          });
        }
      });
    }
  }

  /// Displays clear guidance when microphone/speech recognition is unavailable.
  void _showVoiceUnavailableHelp() {
    if (!mounted) return;

    if (!kIsWeb && defaultTargetPlatform == TargetPlatform.windows) {
      showDialog(
        context: context,
        builder: (ctx) => AlertDialog(
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
          title: const Row(
            children: [
              Icon(Icons.mic_off_rounded, color: Color(0xFFE53935), size: 26),
              SizedBox(width: 10),
              Expanded(
                child: Text(
                  "വോയിസ് ഇൻപുട്ട് സഹായം",
                  style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
                ),
              ),
            ],
          ),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                "വോയിസ് ഇൻപുട്ട് ഉപയോഗിക്കാനുള്ള വഴികൾ:",
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 14),
              ),
              const SizedBox(height: 12),
              Container(
                padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(
                  color: const Color(0xFFF0FDF4),
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(color: const Color(0xFF86EFAC)),
                ),
                child: const Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Icon(Icons.check_circle_outline, color: Color(0xFF16A34A), size: 20),
                    SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        "Google Chrome ബ്രൗസറിൽ പ്രവർത്തിപ്പിക്കുക:\nflutter run -d chrome\n(മലയാളം & ഇംഗ്ലീഷ് വോയിസ് നേരിട്ട് പ്രവർത്തിക്കും)",
                        style: TextStyle(fontSize: 13, height: 1.35),
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 10),
              const Text(
                "• Android ഫോണിലോ എമുലേറ്ററിലോ പ്രവർത്തിപ്പിക്കുക:\n  flutter run -d android",
                style: TextStyle(fontSize: 13, height: 1.35),
              ),
              const SizedBox(height: 8),
              const Text(
                "• വിൻഡോസ് ഡെസ്ക്ടോപ്പിൽ: Settings > Privacy & security > Microphone & Speech ഓൺ ചെയ്യുക.",
                style: TextStyle(fontSize: 13, height: 1.35),
              ),
              const SizedBox(height: 8),
              const Text(
                "• ഇപ്പോൾ താഴെയുള്ള ടെക്സ്റ്റ് ബോക്സ് വഴി എഴുതിയും സംസാരിക്കാം.",
                style: TextStyle(fontSize: 13, color: Color(0xFF4D8F80)),
              ),
            ],
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx),
              child: const Text("ശരി (OK)", style: TextStyle(color: Color(0xFF4D8F80), fontSize: 15)),
            ),
          ],
        ),
      );
    } else if (kIsWeb) {
      ScaffoldMessenger.of(context).clearSnackBars();
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: const Text(
            "വോയിസ് ഇൻപുട്ട് ആരംഭിക്കാൻ കഴിഞ്ഞില്ല. ബ്രൗസറിലെ Microphone അനുമതിയും Windows Privacy Microphone സെറ്റിങ്സും പരിശോധിക്കുക.",
            style: TextStyle(fontSize: 14),
          ),
          backgroundColor: const Color(0xFFD32F2F),
          duration: const Duration(seconds: 4),
          action: SnackBarAction(
            label: "ശരി",
            textColor: Colors.white,
            onPressed: () {},
          ),
        ),
      );
    } else {
      ScaffoldMessenger.of(context).clearSnackBars();
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            "മൈക്രോഫോൺ പ്രവർത്തനസജ്ജമല്ല. ഫോൺ Settings-ൽ മൈക്രോഫോൺ അനുമതി പരിശോധിക്കുക.",
            style: TextStyle(fontSize: 14),
          ),
          backgroundColor: Color(0xFF4D8F80),
          duration: Duration(seconds: 4),
        ),
      );
    }
  }

  // ==========================================================
  // TOGGLE VOICE INPUT (MICROPHONE)
  // ==========================================================

  Future<void> toggleListening() async {
    // 1. If currently listening, stop and submit
    if (isListening || speechToText.isListening) {
      try {
        await speechToText.stop();
      } catch (e) {
        debugPrint('[STT] Stop exception: $e');
      }
      if (mounted) {
        setState(() => isListening = false);
      }
      _finishVoiceInputAndSend();
      return;
    }

    // 2. Stop TTS playback if currently active so it doesn't feed back into mic
    if (isSpeaking) {
      await stopSpeaking();
    }

    // 3. Ensure speech recognition is initialized
    if (!speechEnabled || !speechToText.isAvailable) {
      final success = await initSpeech();
      if (!success) {
        if (!mounted) return;
        _showVoiceUnavailableHelp();
        return;
      }
    }

    // 4. Cancel any dangling session before starting
    try {
      if (speechToText.isListening) {
        await speechToText.cancel();
      }
    } catch (_) {}

    // 5. Start listening
    try {
      if (mounted) {
        setState(() {
          isListening = true;
        });
      }
      messageController.clear();

      final options = stt.SpeechListenOptions(
        listenMode: kIsWeb ? stt.ListenMode.confirmation : stt.ListenMode.dictation,
        pauseFor: const Duration(seconds: 4), // 4 seconds for elders to comfortably pause
        listenFor: const Duration(seconds: 60), // Up to 60 seconds listening window
        partialResults: true,
        localeId: speechLocaleId,
        cancelOnError: true, // Stop on permanent error instead of infinite callback loop
      );

      await speechToText.listen(
        onResult: (result) {
          if (!mounted || !isListening) return;
          setState(() {
            messageController.text = result.recognizedWords;
          });
          // Submit as soon as final result is confirmed with content (mobile)
          if (result.finalResult && result.recognizedWords.trim().isNotEmpty) {
            speechToText.stop();
            if (mounted) {
              setState(() => isListening = false);
            }
            _finishVoiceInputAndSend();
          }
        },
        listenOptions: options,
      );
    } catch (e) {
      debugPrint('[STT] Exception during listen: $e');
      if (mounted) {
        setState(() => isListening = false);
        final errLower = e.toString().toLowerCase();
        if (errLower.contains('already started') || errLower.contains('invalidstateerror')) {
          try {
            await speechToText.cancel();
          } catch (_) {}
        } else {
          _handleSpeechError(e.toString());
        }
      }
    }
  }

  // ==========================================================
  // SEND MESSAGE TO BACKEND
  // ==========================================================

  Future<void> _endCurrentSession({String status = 'completed'}) async {
    if (!_sessionStarted || _sessionEnded) return;
    _sessionEnded = true;
    await LocalStorageService.endInteractionSession(
      elderId: elderId,
      sessionId: sessionId,
      status: status,
      token: token,
      baseUrl: baseUrl,
    );
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _isAppInForeground = (state == AppLifecycleState.resumed);
    if (state == AppLifecycleState.detached) {
      _endCurrentSession(status: 'completed');
    }
  }

  Future<void> sendMessage({
    ChatMessage? retryMsg,
    String? explicitText,
    String interactionSource = 'text',
    MedicationReminderItem? pendingReminder,
  }) async {
    if (isThinking) return;

    if (retryMsg == null && explicitText == null && _selectedImageBytes != null) {
      if (isListening) {
        await speechToText.stop();
        setState(() => isListening = false);
      }
      if (isSpeaking) {
        await stopSpeaking();
      }
      final bytes = _selectedImageBytes!;
      final name = _selectedImageName ?? "medicine.jpg";
      final question = messageController.text.trim();
      _sendOcrMedicineAnalysis(
        imageBytes: bytes,
        fileName: name,
        questionText: question,
      );
      return;
    }

    final text = retryMsg != null
        ? retryMsg.text
        : (explicitText?.trim() ?? messageController.text.trim());
    if (text.isEmpty) return;

    if (retryMsg == null) {
      // Stop speaking or listening if active
      if (isListening) {
        await speechToText.stop();
        setState(() => isListening = false);
      }
      if (isSpeaking) {
        await stopSpeaking();
      }
    }

    final effectiveSource = retryMsg != null
        ? retryMsg.interactionSource
        : (isSubmittingVoice ? 'voice' : interactionSource);
    final userMsgId = retryMsg?.id ??
        'msg_${elderId}_${DateTime.now().millisecondsSinceEpoch}_u';
    final userMsg = retryMsg ??
        ChatMessage(
          id: userMsgId,
          elderId: elderId,
          sessionId: sessionId,
          text: text,
          isUser: true,
          timestamp: DateTime.now(),
          syncStatus: 'pending',
          interactionSource: effectiveSource,
        );

    // 1. SAVE USER MESSAGE TO SQLITE BEFORE NETWORK REQUEST
    final initialType = ProactiveCareService.instance.activeReminder != null
        ? 'system_initiated'
        : 'user_initiated';
    final msgMeta = {
      'interaction_type': initialType,
      'interaction_source': effectiveSource,
    };
    if (!_sessionStarted) {
      _sessionStarted = true;
      await LocalStorageService.startInteractionSession(
        elderId: elderId,
        sessionId: sessionId,
        interactionType: initialType,
        interactionSource: effectiveSource,
      );
    }

    await LocalStorageService.saveChatMessage(
      id: userMsg.id,
      elderId: userMsg.elderId,
      sessionId: userMsg.sessionId,
      role: 'user',
      text: userMsg.text,
      timestamp: userMsg.timestamp,
      metadata: msgMeta,
      syncStatus: 'pending',
    );

    if (retryMsg == null) {
      setState(() {
        messages.add(userMsg);
        isThinking = true;
        offlineNotice = null;
        pendingRetryMessage = null;
      });
      messageController.clear();
      scrollToBottom();
    } else {
      setState(() {
        isThinking = true;
        offlineNotice = null;
        pendingRetryMessage = null;
      });
    }

    try {
      // Check if user input is an adherence acknowledgement to an active/due medication reminder
      final activeOrFallbackReminder = pendingReminder ??
          ProactiveCareService.instance.activeReminder ??
          _fallbackReminder;
      final proactiveAck = await ProactiveCareService.instance.processSpeechInput(
        elderId: elderId,
        userSpeech: text,
        explicitReminder: activeOrFallbackReminder,
        token: token,
        baseUrl: baseUrl,
      );

      if (proactiveAck != null) {
        final replyText = proactiveAck['response']?.toString() ?? "ശരി, ഞാൻ കുറിച്ചു വെച്ചിട്ടുണ്ട്.";
        const proactiveMeta = {
          'interaction_type': 'system_initiated',
          'interaction_source': 'proactive_reminder',
        };
        final assistantMsg = ChatMessage(
          elderId: elderId,
          sessionId: sessionId,
          text: replyText,
          isUser: false,
          timestamp: DateTime.now(),
          syncStatus: 'synced',
        );
        await LocalStorageService.saveChatMessage(
          id: assistantMsg.id,
          elderId: elderId,
          sessionId: sessionId,
          role: 'assistant',
          text: replyText,
          timestamp: assistantMsg.timestamp,
          metadata: proactiveMeta,
          syncStatus: 'synced',
        );
        if (mounted) {
          setState(() {
            messages.add(assistantMsg);
            isThinking = false;
            _fallbackReminder = null;
          });
          scrollToBottom();
          await playSpeech(replyText, waitForCompletion: true);
        }
        return;
      }

      // 2. Strict conversation context for Gemini: current elder & session only
      final matching = messages
          .where((m) => m.elderId == elderId && m.sessionId == sessionId && m.id != userMsg.id)
          .toList();
      final recentHistory = matching.length > 10 ? matching.sublist(matching.length - 10) : matching;
      final historyList = recentHistory
          .map((m) => {
                "role": m.isUser ? "user" : "model",
                "text": m.text,
              })
          .toList();

      final response = await http.post(
        Uri.parse(chatUrl),
        headers: {
          "Content-Type": "application/json",
          if (token.isNotEmpty) "Authorization": "Bearer $token",
        },
        body: jsonEncode({
          "message": text,
          "history": historyList,
          "elder_id": elderId,
          "session_id": sessionId,
          "message_id": userMsg.id,
          "interaction_type": initialType,
          "interaction_source": effectiveSource,
          if (activeOrFallbackReminder != null)
            "pending_reminder_id": activeOrFallbackReminder.reminderId,
        }),
      ).timeout(const Duration(seconds: 35));

      if (response.statusCode == 200) {
        final data = jsonDecode(utf8.decode(response.bodyBytes));
        final String rawReply = data["response"] ??
            "ക്ഷമിക്കണം അപ്പൂപ്പാ, എനിക്ക് മറുപടി നൽകാൻ കഴിഞ്ഞില്ല.";
        final String reply = _sanitizeResponseText(rawReply);
        final String? audioUrl = data["audio_url"];
        final String assistantMsgId = data["message_id"] ??
            'msg_${elderId}_${DateTime.now().millisecondsSinceEpoch}_a';

        // 3. Mark user message as synced in SQLite
        await LocalStorageService.markMessageSynced(userMsg.id);

        // 4. Save Gemini response to SQLite
        final assistantMsg = ChatMessage(
          id: assistantMsgId,
          elderId: elderId,
          sessionId: sessionId,
          text: reply,
          isUser: false,
          audioUrl: audioUrl,
          timestamp: DateTime.now(),
          syncStatus: 'synced',
        );

        await LocalStorageService.saveChatMessage(
          id: assistantMsg.id,
          elderId: assistantMsg.elderId,
          sessionId: assistantMsg.sessionId,
          role: 'assistant',
          text: assistantMsg.text,
          audioUrl: assistantMsg.audioUrl,
          timestamp: assistantMsg.timestamp,
          metadata: msgMeta,
          syncStatus: 'synced',
        );

        if (mounted) {
          setState(() {
            // Update user message sync status in UI
            final idx = messages.indexWhere((m) => m.id == userMsg.id);
            if (idx != -1) {
              messages[idx] = ChatMessage(
                id: userMsg.id,
                elderId: userMsg.elderId,
                sessionId: userMsg.sessionId,
                text: userMsg.text,
                isUser: userMsg.isUser,
                timestamp: userMsg.timestamp,
                syncStatus: 'synced',
              );
            }
            messages.add(assistantMsg);
            isThinking = false;
            offlineNotice = null;
            pendingRetryMessage = null;
          });
          scrollToBottom();

          // Sync any previously queued offline records
          _triggerBackgroundSync();

          // If backend LLM disambiguation resolved an active reminder, sync local state & clear fallback
          final remAction = data["reminder_action"];
          if (remAction is Map && activeOrFallbackReminder != null) {
            final actStatus = remAction["status"]?.toString();
            if (actStatus == 'taken' ||
                actStatus == 'not_taken' ||
                actStatus == 'remind_later') {
              final actSnooze = (remAction["snooze_minutes"] as num?)?.toInt();
              await MedicationReminderService.instance.recordAdherenceResponse(
                elderId: elderId,
                item: activeOrFallbackReminder,
                response: actStatus!,
                snoozeMinutes: actSnooze,
              );
              ProactiveCareService.instance.clearActiveReminder();
              if (mounted) {
                setState(() {
                  _fallbackReminder = null;
                });
              }
            }
          }

          // Speak the response using the synchronized TTS engine
          await playSpeech(reply, audioUrl: audioUrl, waitForCompletion: true);

          // Deliver any follow-up medication reminder queued during the exchange
          final followUps = data["follow_up_messages"] as List<dynamic>? ?? [];
          for (final item in followUps) {
            if (item is! Map) continue;
            final fText = _sanitizeResponseText(item["text"]?.toString() ?? "");
            if (fText.isEmpty) continue;
            final fAudio = item["audio_url"]?.toString();
            final fMsgId = item["message_id"]?.toString() ??
                'msg_${elderId}_${DateTime.now().millisecondsSinceEpoch}_r';
            final fMsg = ChatMessage(
              id: fMsgId,
              elderId: elderId,
              sessionId: sessionId,
              text: fText,
              isUser: false,
              audioUrl: fAudio,
              timestamp: DateTime.now(),
              syncStatus: 'synced',
              interactionSource: 'proactive_reminder',
            );
            await LocalStorageService.saveChatMessage(
              id: fMsg.id,
              elderId: fMsg.elderId,
              sessionId: fMsg.sessionId,
              role: 'assistant',
              text: fMsg.text,
              audioUrl: fMsg.audioUrl,
              timestamp: fMsg.timestamp,
              metadata: const {
                'interaction_type': 'system_initiated',
                'interaction_source': 'proactive_reminder',
              },
              syncStatus: 'synced',
            );
            MedicationReminderItem? followUpRemItem;
            if (item["type"] == "medication_reminder") {
              followUpRemItem = MedicationReminderItem(
                reminderId: item["reminder_id"]?.toString(),
                userId: elderId,
                medicineName: item["medicine_name"]?.toString() ?? 'മരുന്ന്',
                dosage: item["dosage"]?.toString() ?? '',
                reminderMessage: fText,
                deliveryStatus: 'delivered',
              );
              ProactiveCareService.instance.setActiveReminder(followUpRemItem);
            }
            if (mounted) {
              setState(() {
                messages.add(fMsg);
              });
              scrollToBottom();
              await playSpeech(fText, audioUrl: fAudio, waitForCompletion: true);
              if (followUpRemItem != null && mounted && _isForegroundReady) {
                ProactiveCareService.instance.markReminderDelivered(followUpRemItem.reminderId);
                _isDeliveringMedicationVoiceFlow = true;
                _awaitingVoiceConfirmationReminder = followUpRemItem;
                _medicationClarificationAttempts = 0;
                await _startMedicationVoiceListening(followUpRemItem);
              }
            }
          }
        }
      } else {
        _handleChatNetworkFailure(userMsg);
      }
    } catch (e) {
      _handleChatNetworkFailure(userMsg);
    }
  }

  void _handleChatNetworkFailure(ChatMessage userMsg) {
    if (!mounted) return;
    setState(() {
      isThinking = false;
      offlineNotice =
          "ഇന്റർനെറ്റ് ലഭ്യമല്ല. ചോദ്യം സേവ് ചെയ്തിട്ടുണ്ട്. താഴെ തൊട്ട് വീണ്ടും ശ്രമിക്കാം.";
      pendingRetryMessage = userMsg;
    });
    scrollToBottom();
  }

  // ==========================================================
  // PLAY SPEECH (FIXED TTS ENGINE WITH RELIABLE FALLBACK)
  // ==========================================================

  String _sanitizeResponseText(String text) {
    if (text.isEmpty) return text;
    var sanitized = text
        .replaceAll(RegExp(r'<(?:thought|reasoning|internal|scratchpad)>.*?</(?:thought|reasoning|internal|scratchpad)>', dotAll: true, caseSensitive: false), '')
        .replaceAll(RegExp(r'<(?:thought|reasoning|internal|scratchpad)>.*', dotAll: true, caseSensitive: false), '')
        .replaceAll(RegExp(r'[^\n.!?]*?[-=]>\s*verified\.?\s*', caseSensitive: false), '')
        .replaceAll(RegExp(r'[*_#`~>\[\]\(\)\{\}\\"\/]'), '')
        .replaceAll(RegExp(r'\s+'), ' ')
        .trim();
    return sanitized.isNotEmpty ? sanitized : text;
  }

  Future<void> playSpeech(
    String text, {
    String? audioUrl,
    bool waitForCompletion = false,
  }) async {
    final cleanText = _sanitizeResponseText(text)
        .replaceAll(RegExp(r'[*_#`~>\[\]\(\)\{\}\\"\/]'), '')
        .replaceAll(RegExp(r'\s+'), ' ')
        .trim();

    if (cleanText.isEmpty) return;

    final thisToken = ++_speechToken;
    if (widget.testPlaySpeechOverride != null) {
      await widget.testPlaySpeechOverride!(
        cleanText,
        audioUrl: audioUrl,
        waitForCompletion: waitForCompletion,
      );
      return;
    }
    _completeActiveSpeech();
    final speechCompleter = Completer<void>();
    _activeSpeechCompleter = speechCompleter;
    debugPrint("[MedicationReminder] playSpeech started (token: $thisToken): $cleanText");

    // Safely stop any ongoing speech synthesis
    try {
      await flutterTts.stop();
    } catch (_) {}

    // If another speech action started, bail out cleanly
    if (_speechToken != thisToken) {
      if (!speechCompleter.isCompleted) speechCompleter.complete();
      return;
    }

    bool streamStarted = false;

    // 1. Try high-fidelity streaming audio from FastAPI
    try {
      String streamUrl;
      if (audioUrl != null && audioUrl.isNotEmpty) {
        streamUrl = audioUrl.startsWith('http')
            ? audioUrl
            : '$baseUrl$audioUrl';
      } else {
        streamUrl = '$baseUrl/api/tts?text=${Uri.encodeComponent(cleanText)}';
      }

      if (_speechToken != thisToken) {
        if (!speechCompleter.isCompleted) speechCompleter.complete();
        return;
      }

      try {
        await audioPlayer.setVolume(1.0);
      } catch (_) {}

      await audioPlayer.play(UrlSource(streamUrl));
      if (_speechToken == thisToken) {
        streamStarted = true;
        debugPrint("[MedicationReminder] AudioPlayer stream initiated successfully");
      }
    } catch (e) {
      debugPrint("[MedicationReminder] AudioPlayer stream playback failed: $e. Checking fallback.");
      // Only abort if user triggered a NEW speech request
      if (_speechToken != thisToken) {
        if (!speechCompleter.isCompleted) speechCompleter.complete();
        return;
      }
      streamStarted = false;
    }

    // 2. Immediate fallback to local flutter_tts ONLY if stream failed and wasn't superseded
    if (!streamStarted && _speechToken == thisToken) {
      try {
        debugPrint("[MedicationReminder] Invoking flutterTts.speak fallback");
        if (mounted) setState(() => isSpeaking = true);
        await flutterTts.speak(cleanText);
        debugPrint("[MedicationReminder] flutterTts.speak completed");
      } catch (e) {
        debugPrint("[MedicationReminder] TTS fallback failed: $e");
        if (mounted && isSpeaking) {
          setState(() => isSpeaking = false);
          speakingWaveController.stop();
          speakingWaveController.reset();
        }
        if (!speechCompleter.isCompleted) speechCompleter.complete();
      }
    }

    if (waitForCompletion && !speechCompleter.isCompleted) {
      try {
        await speechCompleter.future.timeout(const Duration(seconds: 25));
      } catch (_) {
        if (!speechCompleter.isCompleted) speechCompleter.complete();
      }
    }
  }

  // ==========================================================
  // STOP SPEAKING
  // ==========================================================

  Future<void> stopSpeaking() async {
    _speechToken++; // Invalidate any pending or resolving play calls
    _completeActiveSpeech();
    try {
      await audioPlayer.stop();
    } catch (_) {}
    try {
      await flutterTts.stop();
    } catch (_) {}

    if (mounted) {
      setState(() {
        isSpeaking = false;
      });
      speakingWaveController.stop();
      speakingWaveController.reset();

      Future.delayed(const Duration(milliseconds: 350), () {
        if (mounted &&
            !isSpeaking &&
            !isListening &&
            !isThinking &&
            !_isDeliveringMedicationVoiceFlow &&
            _awaitingVoiceConfirmationReminder == null) {
          MedicationReminderService.instance.processNextPendingReminder();
        }
      });
    }
  }

  // ==========================================================
  // CONVERSATION HISTORY SHEET & REPLAY
  // ==========================================================

  void _showConversationSheet() {
    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) {
        return Container(
          height: MediaQuery.of(context).size.height * 0.72,
          decoration: const BoxDecoration(
            color: Color(0xFFF4F8F6),
            borderRadius: BorderRadius.vertical(top: Radius.circular(28)),
          ),
          child: Column(
            children: [
              Container(
                margin: const EdgeInsets.symmetric(vertical: 12),
                width: 44,
                height: 5,
                decoration: BoxDecoration(
                  color: Colors.black26,
                  borderRadius: BorderRadius.circular(3),
                ),
              ),
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 6),
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const Text(
                      "സംഭാഷണങ്ങൾ",
                      style: TextStyle(
                        fontSize: 20,
                        fontWeight: FontWeight.bold,
                        color: Color(0xFF315D54),
                      ),
                    ),
                    IconButton(
                      icon: const Icon(Icons.close, color: Color(0xFF315D54)),
                      onPressed: () => Navigator.of(ctx).pop(),
                    ),
                  ],
                ),
              ),
              const Divider(height: 1),
              Expanded(
                child: messages.isEmpty
                    ? const Center(
                        child: Text(
                          "സംഭാഷണം തുടങ്ങിയിട്ടില്ല. താഴെ മൈക്കിൽ തൊട്ട് പറയൂ!",
                          style: TextStyle(fontSize: 16, color: Colors.black45),
                        ),
                      )
                    : ListView.builder(
                        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
                        itemCount: messages.length + (hasEarlierMessages ? 1 : 0),
                        itemBuilder: (context, index) {
                          if (hasEarlierMessages && index == 0) {
                            return Center(
                              child: Padding(
                                padding: const EdgeInsets.symmetric(vertical: 8),
                                child: isLoadingEarlier
                                    ? const SizedBox(
                                        width: 24,
                                        height: 24,
                                        child: CircularProgressIndicator(
                                          strokeWidth: 2,
                                          color: Color(0xFF4D8F80),
                                        ),
                                      )
                                    : TextButton.icon(
                                        onPressed: _loadEarlierMessages,
                                        icon: const Icon(Icons.history, size: 18, color: Color(0xFF315D54)),
                                        label: const Text(
                                          "പഴയ സന്ദേശങ്ങൾ കാണുക (Load Earlier)",
                                          style: TextStyle(
                                            color: Color(0xFF315D54),
                                            fontWeight: FontWeight.bold,
                                            fontSize: 13,
                                          ),
                                        ),
                                      ),
                              ),
                            );
                          }

                          final msgIndex = hasEarlierMessages ? index - 1 : index;
                          final msg = messages[msgIndex];
                          final timeStr =
                              "${msg.timestamp.hour.toString().padLeft(2, '0')}:${msg.timestamp.minute.toString().padLeft(2, '0')}";

                          return Align(
                            alignment: msg.isUser
                                ? Alignment.centerRight
                                : Alignment.centerLeft,
                            child: Container(
                              margin: const EdgeInsets.symmetric(vertical: 6),
                              padding: const EdgeInsets.all(14),
                              constraints: BoxConstraints(
                                maxWidth: MediaQuery.of(context).size.width * 0.82,
                              ),
                              decoration: BoxDecoration(
                                color: msg.isUser
                                    ? const Color(0xFFD3ECE5)
                                    : Colors.white,
                                borderRadius: BorderRadius.circular(16),
                                boxShadow: [
                                  BoxShadow(
                                    color: Colors.black.withValues(alpha: 0.04),
                                    blurRadius: 6,
                                    offset: const Offset(0, 2),
                                  ),
                                ],
                              ),
                              child: Column(
                                crossAxisAlignment: msg.isUser
                                    ? CrossAxisAlignment.end
                                    : CrossAxisAlignment.start,
                                children: [
                                  Row(
                                    crossAxisAlignment: CrossAxisAlignment.start,
                                    mainAxisSize: MainAxisSize.min,
                                    children: [
                                      Flexible(
                                        child: Text(
                                          msg.text,
                                          style: TextStyle(
                                            fontSize: 15,
                                            height: 1.42,
                                            color: msg.isUser
                                                ? const Color(0xFF1E3833)
                                                : const Color(0xFF2C3E3A),
                                          ),
                                        ),
                                      ),
                                      if (!msg.isUser) ...[
                                        const SizedBox(width: 8),
                                        GestureDetector(
                                          onTap: () {
                                            playSpeech(msg.text, audioUrl: msg.audioUrl);
                                          },
                                          child: Container(
                                            padding: const EdgeInsets.all(6),
                                            decoration: const BoxDecoration(
                                              color: Color(0xFFE8F4F1),
                                              shape: BoxShape.circle,
                                            ),
                                            child: const Icon(
                                              Icons.volume_up,
                                              size: 18,
                                              color: Color(0xFF4D8F80),
                                            ),
                                          ),
                                        ),
                                      ],
                                    ],
                                  ),
                                  const SizedBox(height: 5),
                                  Row(
                                    mainAxisSize: MainAxisSize.min,
                                    children: [
                                      Text(
                                        timeStr,
                                        style: TextStyle(
                                          fontSize: 11,
                                          color: msg.isUser
                                              ? const Color(0xFF437166)
                                              : Colors.black38,
                                        ),
                                      ),
                                      if (msg.isUser) ...[
                                        const SizedBox(width: 4),
                                        Icon(
                                          msg.syncStatus == 'synced'
                                              ? Icons.done_all
                                              : Icons.cloud_queue,
                                          size: 13,
                                          color: msg.syncStatus == 'synced'
                                              ? const Color(0xFF315D54)
                                              : const Color(0xFFE65100),
                                        ),
                                      ],
                                    ],
                                  ),
                                ],
                              ),
                            ),
                          );
                        },
                      ),
              ),
            ],
          ),
        );
      },
    );
  }

  // ==========================================================
  // CONNECTION ERROR
  // ==========================================================

  void showConnectionError() {
    if (!mounted) return;
    setState(() {
      isThinking = false;
      messages.add(
        ChatMessage(
          text: "ക്ഷമിക്കണം, ഇപ്പോൾ സെർവറുമായി ബന്ധപ്പെടാൻ കഴിയുന്നില്ല.",
          isUser: false,
        ),
      );
    });
    scrollToBottom();
  }

  // ==========================================================
  // SCROLL TO BOTTOM
  // ==========================================================

  void scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!scrollController.hasClients) return;
      scrollController.animateTo(
        scrollController.position.maxScrollExtent,
        duration: const Duration(milliseconds: 300),
        curve: Curves.easeOut,
      );
    });
  }

  // ==========================================================
  // DISPOSE
  // ==========================================================

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _endCurrentSession(status: 'completed');
    _speechToken++;
    _completeActiveSpeech();
    _medicationListenTimeoutTimer?.cancel();
    _reminderSubscription?.cancel();
    ProactiveCareService.instance.stopBackendCheckinPolling();
    MedicationReminderService.instance.stopEvaluator();
    robotController.dispose();
    speakingWaveController.dispose();
    messageController.dispose();
    scrollController.dispose();
    try {
      _audioPlayer?.dispose();
    } catch (_) {}
    try {
      flutterTts.stop().catchError((_) {});
    } catch (_) {}
    try {
      speechToText.stop().catchError((_) {});
    } catch (_) {}
    super.dispose();
  }

  // ==========================================================
  // LOGOUT HANDLER
  // ==========================================================

  void _confirmAndLogout() {
    showDialog(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => AlertDialog(
        backgroundColor: const Color(0xFF142427),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(16),
        ),
        title: const Text(
          "ലോഗ് ഔട്ട് ചെയ്യണോ?\nLog Out?",
          style: TextStyle(color: Colors.white, fontSize: 22, fontWeight: FontWeight.bold),
        ),
        content: const Text(
          "അക്കൗണ്ടിൽ നിന്ന് പുറത്ത് കടക്കാൻ ആഗ്രഹിക്കുന്നുണ്ടോ?\nAre you sure you want to log out?",
          style: TextStyle(color: Color(0xFFB0BEC5), fontSize: 16),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(),
            child: const Text("അല്ല (Cancel)", style: TextStyle(color: Colors.white70, fontSize: 16)),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: const Color(0xFFD32F2F),
              foregroundColor: Colors.white,
              padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 10),
            ),
            onPressed: () async {
              Navigator.of(ctx).pop();
              try {
                if (isSpeaking) await stopSpeaking();
                if (isListening) await speechToText.stop();
              } catch (_) {}
              await _endCurrentSession(status: 'completed');
              widget.onLogout();
            },
            child: const Text("ലോഗ് ഔട്ട് (Log Out)", style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold)),
          ),
        ],
      ),
    );
  }

  // ==========================================================
  // PROFILE NAVIGATION HANDLER
  // ==========================================================

  void _navigateToProfile() async {
    await Navigator.of(context).push(
      MaterialPageRoute(
        builder: (ctx) => ProfileScreen(
          session: widget.session,
          baseUrl: baseUrl,
          onProfileUpdated: () async {
            final updated = await LocalStorageService.getActiveSession();
            if (updated != null && mounted) {
              setState(() {
                _customElderName = updated['name'];
              });
            }
          },
        ),
      ),
    );
    final updated = await LocalStorageService.getActiveSession();
    if (updated != null && mounted) {
      setState(() {
        _customElderName = updated['name'];
      });
    }
  }

  // ==========================================================
  // EMERGENCY SOS HANDLER
  // ==========================================================

  void _retryPendingEmergencyAlerts() async {
    try {
      final synced = await LocalStorageService.syncPendingEmergencyAlerts(baseUrl, token);
      if (synced > 0) {
        debugPrint("[EmergencySOS] Synchronized $synced pending offline emergency alerts");
      }
    } catch (e) {
      debugPrint("[EmergencySOS] Background sync check notice: $e");
    }
  }

  Future<void> _openEmergencySosDialog() async {
    final profile = await LocalStorageService.getElderProfileLocally(elderId);
    final cgName = profile['caregiver_name'] ?? widget.session['caregiver_name'];
    final cgPhone = profile['caregiver_phone'] ?? widget.session['caregiver_phone'];

    if (!mounted) return;
    await EmergencySosDialog.show(
      context,
      elderId: elderId,
      elderName: elderName,
      token: token,
      baseUrl: baseUrl,
      caregiverName: cgName,
      caregiverPhone: cgPhone,
      onPlaySpeech: (text, {audioUrl}) => playSpeech(text, audioUrl: audioUrl),
    );
  }

  // ==========================================================
  // BUILD UI
  // ==========================================================

  @override
  Widget build(BuildContext context) {
    final lastMessage = messages.isNotEmpty ? messages.last : null;

    return Scaffold(
      backgroundColor: const Color(0xFFF4F8F6),
      resizeToAvoidBottomInset: false,
      body: SafeArea(
        child: Column(
          children: [
            // ------------------------------------------------
            // HEADER
            // ------------------------------------------------
            Padding(
              padding: const EdgeInsets.symmetric(
                horizontal: 24,
                vertical: 16,
              ),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  InkWell(
                    onTap: _navigateToProfile,
                    borderRadius: BorderRadius.circular(12),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Text(
                                elderName,
                                style: const TextStyle(
                                  fontSize: 24,
                                  fontWeight: FontWeight.bold,
                                  color: Color(0xFF315D54),
                                ),
                              ),
                              const SizedBox(width: 6),
                              const Icon(Icons.arrow_forward_ios_rounded, size: 14, color: Color(0xFF71847E)),
                            ],
                          ),
                          const SizedBox(height: 3),
                          Text(
                            widget.session['caregiver_linking_code'] != null &&
                                    widget.session['caregiver_linking_code']!.isNotEmpty
                                ? "കെയർ കോഡ്: ${widget.session['caregiver_linking_code']}"
                                : "നിങ്ങളുടെ കൂട്ടുകാരൻ",
                            style: const TextStyle(
                              fontSize: 14,
                              color: Color(0xFF71847E),
                              fontWeight: FontWeight.w500,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),

                  // Status Indicator / Audio control / Profile / Medications / Chat / Logout
                  Row(
                    children: [
                      if (isSpeaking)
                        Container(
                          margin: const EdgeInsets.only(right: 8),
                          child: IconButton(
                            icon: const Icon(Icons.volume_off, color: Color(0xFF4D8F80)),
                            tooltip: "ശബ്ദം നിർത്തുക",
                            onPressed: stopSpeaking,
                          ),
                        ),
                      Container(
                        margin: const EdgeInsets.only(right: 8),
                        decoration: BoxDecoration(
                          color: const Color(0xFFFFEBEE),
                          shape: BoxShape.circle,
                          border: Border.all(color: const Color(0xFFEF9A9A)),
                          boxShadow: [
                            BoxShadow(
                              color: const Color(0xFFD32F2F).withValues(alpha: 0.15),
                              blurRadius: 8,
                              offset: const Offset(0, 2),
                            ),
                          ],
                        ),
                        child: IconButton(
                          key: const Key('header_sos_button'),
                          icon: const Icon(Icons.emergency_rounded, color: Color(0xFFD32F2F)),
                          tooltip: "SOS സഹായം (Emergency)",
                          onPressed: _openEmergencySosDialog,
                        ),
                      ),
                      Container(
                        margin: const EdgeInsets.only(right: 8),
                        decoration: BoxDecoration(
                          color: Colors.white,
                          shape: BoxShape.circle,
                          boxShadow: [
                            BoxShadow(
                              color: Colors.black.withValues(alpha: 0.05),
                              blurRadius: 10,
                              offset: const Offset(0, 4),
                            ),
                          ],
                        ),
                        child: IconButton(
                          key: const Key('profile_button'),
                          icon: const Icon(Icons.person_rounded, color: Color(0xFF00796B)),
                          tooltip: "പ്രൊഫൈൽ (Profile)",
                          onPressed: _navigateToProfile,
                        ),
                      ),
                      Container(
                        margin: const EdgeInsets.only(right: 8),
                        decoration: BoxDecoration(
                          color: Colors.white,
                          shape: BoxShape.circle,
                          boxShadow: [
                            BoxShadow(
                              color: Colors.black.withValues(alpha: 0.05),
                              blurRadius: 10,
                              offset: const Offset(0, 4),
                            ),
                          ],
                        ),
                        child: IconButton(
                          icon: const Icon(Icons.medication_rounded, color: Color(0xFF00796B)),
                          tooltip: "മരുന്നുകൾ (Medications)",
                          onPressed: _showMedicationsSheet,
                        ),
                      ),
                      Container(
                        margin: const EdgeInsets.only(right: 8),
                        decoration: BoxDecoration(
                          color: Colors.white,
                          shape: BoxShape.circle,
                          boxShadow: [
                            BoxShadow(
                              color: Colors.black.withValues(alpha: 0.05),
                              blurRadius: 10,
                              offset: const Offset(0, 4),
                            ),
                          ],
                        ),
                        child: IconButton(
                          icon: const Icon(Icons.chat_bubble_outline, color: Color(0xFF4D8F80)),
                          tooltip: "സംഭാഷണങ്ങൾ",
                          onPressed: _showConversationSheet,
                        ),
                      ),
                      // Prominent Elderly-Friendly Logout Action Button
                      Container(
                        margin: const EdgeInsets.only(left: 6),
                        decoration: BoxDecoration(
                          color: const Color(0xFFFDE8E8),
                          borderRadius: BorderRadius.circular(16),
                          border: Border.all(color: const Color(0xFFFFCDD2)),
                          boxShadow: [
                            BoxShadow(
                              color: Colors.black.withValues(alpha: 0.05),
                              blurRadius: 6,
                              offset: const Offset(0, 2),
                            ),
                          ],
                        ),
                        child: InkWell(
                          onTap: _confirmAndLogout,
                          borderRadius: BorderRadius.circular(16),
                          child: const Padding(
                            padding: EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                            child: Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                Icon(Icons.logout_rounded, color: Color(0xFFD32F2F), size: 20),
                                SizedBox(width: 4),
                                Text(
                                  "ലോഗ് ഔട്ട്",
                                  style: TextStyle(
                                    color: Color(0xFFD32F2F),
                                    fontWeight: FontWeight.bold,
                                    fontSize: 14,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                ],
              ),
            ),

            // ------------------------------------------------
            // LARGE HIGH-VISIBILITY EMERGENCY SOS ACTION BUTTON
            // ------------------------------------------------
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 4),
              child: Container(
                width: double.infinity,
                decoration: BoxDecoration(
                  gradient: const LinearGradient(
                    colors: [Color(0xFFE53935), Color(0xFFC62828)],
                    begin: Alignment.centerLeft,
                    end: Alignment.centerRight,
                  ),
                  borderRadius: BorderRadius.circular(20),
                  boxShadow: [
                    BoxShadow(
                      color: const Color(0xFFD32F2F).withValues(alpha: 0.35),
                      blurRadius: 10,
                      offset: const Offset(0, 4),
                    ),
                  ],
                ),
                child: Material(
                  color: Colors.transparent,
                  child: InkWell(
                    key: const Key('home_sos_button'),
                    onTap: _openEmergencySosDialog,
                    borderRadius: BorderRadius.circular(20),
                    child: const Padding(
                      padding: EdgeInsets.symmetric(horizontal: 20, vertical: 12),
                      child: Row(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Icon(Icons.emergency_rounded, color: Colors.white, size: 28),
                          SizedBox(width: 10),
                          Text(
                            "അടിയന്തര സഹായം (EMERGENCY SOS)",
                            style: TextStyle(
                              color: Colors.white,
                              fontWeight: FontWeight.bold,
                              fontSize: 16,
                              letterSpacing: 0.5,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
            ),

            // ------------------------------------------------
            // ROBOT WIDGET WITH LIVELY SPEAKING ANIMATIONS
            // ------------------------------------------------
            Expanded(
              flex: 5,
              child: Center(
                child: FittedBox(
                  fit: BoxFit.contain,
                  child: RobotWidget(
                    robotAnimation: robotController,
                    speakingAnimation: speakingWaveController,
                    isSpeaking: isSpeaking,
                    isThinking: isThinking,
                    isListening: isListening,
                    onTap: () {
                      if (isSpeaking) {
                        stopSpeaking();
                      } else if (!isThinking) {
                        toggleListening();
                      }
                    },
                  ),
                ),
              ),
            ),

            // ------------------------------------------------
            // STATUS BADGE
            // ------------------------------------------------
            AnimatedSwitcher(
              duration: const Duration(milliseconds: 250),
              child: Container(
                key: ValueKey("$isSpeaking-$isThinking-$isListening"),
                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 7),
                decoration: BoxDecoration(
                  color: isSpeaking
                      ? const Color(0xFFE5F5F0)
                      : isListening
                          ? const Color(0xFFFFEBEB)
                          : isThinking
                              ? const Color(0xFFEFF5F3)
                              : Colors.white,
                  borderRadius: BorderRadius.circular(20),
                  border: Border.all(
                    color: isSpeaking
                        ? const Color(0xFF72B8A7)
                        : isListening
                            ? const Color(0xFFEF9A9A)
                            : isThinking
                                ? const Color(0xFF9CCFC3)
                                : Colors.transparent,
                    width: 1.2,
                  ),
                  boxShadow: [
                    BoxShadow(
                      color: Colors.black.withValues(alpha: 0.04),
                      blurRadius: 8,
                      offset: const Offset(0, 2),
                    ),
                  ],
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    if (isSpeaking) ...[
                      const Icon(Icons.volume_up, size: 20, color: Color(0xFF4D8F80)),
                      const SizedBox(width: 8),
                      const Text(
                        "ഞാൻ സംസാരിക്കുകയാണ്...",
                        style: TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w600,
                          color: Color(0xFF315D54),
                        ),
                      ),
                    ] else if (isListening) ...[
                      Container(
                        width: 10,
                        height: 10,
                        decoration: const BoxDecoration(
                          color: Color(0xFFD32F2F),
                          shape: BoxShape.circle,
                        ),
                      ),
                      const SizedBox(width: 8),
                      const Text(
                        "കേൾക്കുന്നു... പറയൂ",
                        style: TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w600,
                          color: Color(0xFFC62828),
                        ),
                      ),
                    ] else if (isThinking) ...[
                      const SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(
                          strokeWidth: 2,
                          color: Color(0xFF4D8F80),
                        ),
                      ),
                      const SizedBox(width: 8),
                      const Text(
                        "ഞാൻ ചിന്തിക്കുകയാണ്...",
                        style: TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w600,
                          color: Color(0xFF4D8F80),
                        ),
                      ),
                    ] else ...[
                      const Icon(Icons.mic_none, size: 20, color: Color(0xFF60756F)),
                      const SizedBox(width: 6),
                      const Text(
                        "മൈക്കിൽ തൊട്ട് സംസാരിക്കൂ",
                        style: TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w600,
                          color: Color(0xFF60756F),
                        ),
                      ),
                    ],
                  ],
                ),
              ),
            ),

            const SizedBox(height: 12),

            // ------------------------------------------------
            // LAST MESSAGE CARD WITH REPLAY AUDIO BUTTON
            // ------------------------------------------------
            if (lastMessage != null)
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 24),
                child: Container(
                  width: double.infinity,
                  padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 14),
                  decoration: BoxDecoration(
                    color: Colors.white,
                    borderRadius: BorderRadius.circular(18),
                    boxShadow: [
                      BoxShadow(
                        blurRadius: 15,
                        offset: const Offset(0, 4),
                        color: Colors.black.withValues(alpha: 0.05),
                      ),
                    ],
                  ),
                  child: Row(
                    children: [
                      Expanded(
                        child: Text(
                          lastMessage.text,
                          maxLines: 3,
                          overflow: TextOverflow.ellipsis,
                          textAlign: TextAlign.start,
                          style: TextStyle(
                            fontSize: 16,
                            height: 1.45,
                            color: lastMessage.isUser
                                ? const Color(0xFF1E3833)
                                : const Color(0xFF2C3E3A),
                            fontWeight: lastMessage.isUser
                                ? FontWeight.w500
                                : FontWeight.normal,
                          ),
                        ),
                      ),
                      if (!lastMessage.isUser) ...[
                        const SizedBox(width: 10),
                        GestureDetector(
                          onTap: () {
                            if (isSpeaking) {
                              stopSpeaking();
                            } else {
                              playSpeech(
                                lastMessage.text,
                                audioUrl: lastMessage.audioUrl,
                              );
                            }
                          },
                          child: Container(
                            padding: const EdgeInsets.all(9),
                            decoration: BoxDecoration(
                              color: isSpeaking
                                  ? const Color(0xFFFFEBEE)
                                  : const Color(0xFFE8F4F1),
                              shape: BoxShape.circle,
                            ),
                            child: Icon(
                              isSpeaking ? Icons.stop : Icons.volume_up_rounded,
                              color: isSpeaking
                                  ? const Color(0xFFD32F2F)
                                  : const Color(0xFF4D8F80),
                              size: 22,
                            ),
                          ),
                        ),
                      ],
                    ],
                  ),
                ),
              ),

            if (_fallbackReminder != null)
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 6),
                child: Container(
                  key: const Key('medication_voice_fallback_banner'),
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                  decoration: BoxDecoration(
                    color: const Color(0xFFE8F5E9),
                    borderRadius: BorderRadius.circular(16),
                    border: Border.all(color: const Color(0xFF81C784)),
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Row(
                        children: [
                          const Icon(Icons.medication_rounded, color: Color(0xFF2E7D32), size: 22),
                          const SizedBox(width: 8),
                          Expanded(
                            child: Text(
                              "${_fallbackReminder!.medicineName} (${_fallbackReminder!.dosage}) - കഴിച്ചോ?",
                              style: const TextStyle(
                                fontSize: 14,
                                fontWeight: FontWeight.bold,
                                color: Color(0xFF1B5E20),
                              ),
                            ),
                          ),
                          IconButton(
                            icon: const Icon(Icons.close, size: 18, color: Color(0xFF2E7D32)),
                            tooltip: "അടയ്ക്കുക",
                            padding: EdgeInsets.zero,
                            constraints: const BoxConstraints(),
                            onPressed: () {
                              setState(() => _fallbackReminder = null);
                            },
                          ),
                        ],
                      ),
                      const SizedBox(height: 6),
                      Wrap(
                        spacing: 8,
                        runSpacing: 6,
                        children: [
                          ActionChip(
                            avatar: const Icon(Icons.mic, size: 16, color: Color(0xFF00796B)),
                            label: const Text("ശബ്ദത്തിൽ പറയൂ"),
                            onPressed: toggleListening,
                          ),
                          ActionChip(
                            label: const Text("കഴിച്ചു"),
                            onPressed: () => _handleMedicationResponse(_fallbackReminder!, 'taken'),
                          ),
                          ActionChip(
                            label: const Text("പിന്നീട്"),
                            onPressed: () => _handleMedicationResponse(_fallbackReminder!, 'remind_later'),
                          ),
                          ActionChip(
                            label: const Text("കഴിച്ചില്ല"),
                            onPressed: () => _handleMedicationResponse(_fallbackReminder!, 'not_taken'),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
              ),

            if (offlineNotice != null)
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 6),
                child: Container(
                  padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
                  decoration: BoxDecoration(
                    color: const Color(0xFFFFF3E0),
                    borderRadius: BorderRadius.circular(16),
                    border: Border.all(color: const Color(0xFFFFB74D)),
                    boxShadow: [
                      BoxShadow(
                        color: Colors.black.withValues(alpha: 0.04),
                        blurRadius: 6,
                        offset: const Offset(0, 2),
                      ),
                    ],
                  ),
                  child: Row(
                    children: [
                      const Icon(Icons.cloud_off, color: Color(0xFFE65100), size: 22),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Text(
                          offlineNotice!,
                          style: const TextStyle(
                            color: Color(0xFFBF360C),
                            fontSize: 13,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ),
                      if (pendingRetryMessage != null)
                        TextButton(
                          onPressed: () => sendMessage(retryMsg: pendingRetryMessage),
                          style: TextButton.styleFrom(
                            backgroundColor: const Color(0xFFE65100),
                            foregroundColor: Colors.white,
                            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
                            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                          ),
                          child: const Text("ശ്രമിക്കുക", style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13)),
                        ),
                    ],
                  ),
                ),
              ),

            // ------------------------------------------------
            // MEDICINE IMAGE PREVIEW BANNER (RETAKE, REPLACE, CANCEL)
            // ------------------------------------------------
            if (_selectedImageBytes != null)
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 6),
                child: Container(
                  key: const Key('image_preview_banner'),
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                  decoration: BoxDecoration(
                    color: Colors.white,
                    borderRadius: BorderRadius.circular(16),
                    border: Border.all(color: const Color(0xFF72B8A7), width: 1.5),
                    boxShadow: [
                      BoxShadow(
                        color: Colors.black.withValues(alpha: 0.05),
                        blurRadius: 8,
                        offset: const Offset(0, 3),
                      ),
                    ],
                  ),
                  child: Row(
                    children: [
                      ClipRRect(
                        borderRadius: BorderRadius.circular(8),
                        child: Image.memory(
                          _selectedImageBytes!,
                          width: 48,
                          height: 48,
                          fit: BoxFit.cover,
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            const Text(
                              "മരുന്നിന്റെ ഫോട്ടോ തിരഞ്ഞെടുത്തു",
                              style: TextStyle(
                                fontSize: 13,
                                fontWeight: FontWeight.bold,
                                color: Color(0xFF1E3833),
                              ),
                            ),
                            Text(
                              _selectedImageName ?? "ചിത്രം തയ്യാറാണ്",
                              style: const TextStyle(
                                fontSize: 11,
                                color: Color(0xFF60756F),
                              ),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ],
                        ),
                      ),
                      IconButton(
                        key: const Key('retake_button'),
                        icon: const Icon(Icons.refresh_rounded, color: Color(0xFF00796B), size: 22),
                        tooltip: "വീണ്ടും എടുക്കുക (Retake)",
                        onPressed: () => _pickMedicineImage(ImageSource.camera),
                      ),
                      IconButton(
                        key: const Key('replace_button'),
                        icon: const Icon(Icons.image_outlined, color: Color(0xFF00796B), size: 22),
                        tooltip: "മാറ്റുക (Replace)",
                        onPressed: () => _pickMedicineImage(ImageSource.gallery),
                      ),
                      IconButton(
                        key: const Key('cancel_image_button'),
                        icon: const Icon(Icons.close_rounded, color: Color(0xFFD32F2F), size: 22),
                        tooltip: "റദ്ദാക്കുക (Cancel)",
                        onPressed: _clearSelectedImage,
                      ),
                    ],
                  ),
                ),
              ),

            const SizedBox(height: 10),

            // ------------------------------------------------
            // BOTTOM BAR: VOICE BUTTON + CAMERA/GALLERY + INPUT + SEND
            // ------------------------------------------------
            Padding(
              padding: const EdgeInsets.fromLTRB(18, 0, 18, 18),
              child: Row(
                children: [
                  // Prominent Microphone Button (Voice Speaking Feature)
                  GestureDetector(
                    key: const Key('mic_button'),
                    onTap: toggleListening,
                    child: Tooltip(
                      message: isListening
                          ? "സംസാരം നിർത്തുക (Stop Listening)"
                          : "സംസാരിക്കുക (Speak via Microphone)",
                      child: AnimatedContainer(
                        duration: const Duration(milliseconds: 250),
                        width: 58,
                        height: 58,
                        decoration: BoxDecoration(
                          color: isListening
                              ? const Color(0xFFE53935)
                              : const Color(0xFF72B8A7),
                          shape: BoxShape.circle,
                          boxShadow: [
                            BoxShadow(
                              color: (isListening
                                      ? const Color(0xFFE53935)
                                      : const Color(0xFF72B8A7))
                                  .withValues(alpha: isListening ? 0.45 : 0.28),
                              blurRadius: isListening ? 16 : 8,
                              spreadRadius: isListening ? 4 : 1,
                              offset: const Offset(0, 4),
                            ),
                          ],
                        ),
                        child: Icon(
                          isListening ? Icons.mic : Icons.mic_none,
                          color: Colors.white,
                          size: 28,
                        ),
                      ),
                    ),
                  ),

                  const SizedBox(width: 8),

                  // Text input container with Camera & Gallery action buttons
                  Expanded(
                    child: Container(
                      decoration: BoxDecoration(
                        color: Colors.white,
                        borderRadius: BorderRadius.circular(30),
                        boxShadow: [
                          BoxShadow(
                            blurRadius: 10,
                            offset: const Offset(0, 2),
                            color: Colors.black.withValues(alpha: 0.06),
                          ),
                        ],
                      ),
                      child: Row(
                        children: [
                          const SizedBox(width: 4),
                          IconButton(
                            key: const Key('camera_button'),
                            icon: const Icon(
                              Icons.camera_alt_rounded,
                              color: Color(0xFF4D8F80),
                              size: 22,
                            ),
                            tooltip: "ക്യാമറ (Camera)",
                            onPressed: () => _pickMedicineImage(ImageSource.camera),
                          ),
                          IconButton(
                            key: const Key('gallery_button'),
                            icon: const Icon(
                              Icons.photo_library_rounded,
                              color: Color(0xFF4D8F80),
                              size: 22,
                            ),
                            tooltip: "ചിത്രങ്ങൾ (Gallery)",
                            onPressed: () => _pickMedicineImage(ImageSource.gallery),
                          ),
                          Expanded(
                            child: TextField(
                              controller: messageController,
                              textInputAction: TextInputAction.send,
                              onSubmitted: (_) => sendMessage(),
                              style: const TextStyle(fontSize: 16),
                              decoration: InputDecoration(
                                hintText: isListening
                                    ? "കേൾക്കുന്നു..."
                                    : (_selectedImageBytes != null
                                        ? "മരുന്നിനെക്കുറിച്ച് ചോദിക്കൂ..."
                                        : "എന്തെങ്കിലും പറയൂ അല്ലെങ്കിൽ എഴുതൂ..."),
                                hintStyle: TextStyle(
                                  color: isListening
                                      ? const Color(0xFFE53935)
                                      : Colors.black38,
                                ),
                                border: InputBorder.none,
                                contentPadding: const EdgeInsets.symmetric(
                                  horizontal: 6,
                                  vertical: 14,
                                ),
                              ),
                            ),
                          ),
                          const SizedBox(width: 6),
                        ],
                      ),
                    ),
                  ),

                  const SizedBox(width: 8),

                  // Send / Stop button
                  GestureDetector(
                    onTap: isSpeaking
                        ? stopSpeaking
                        : (isListening ? toggleListening : sendMessage),
                    child: Container(
                      width: 58,
                      height: 58,
                      decoration: BoxDecoration(
                        color: isSpeaking
                            ? const Color(0xFFE57373)
                            : const Color(0xFF5AA694),
                        shape: BoxShape.circle,
                        boxShadow: [
                          BoxShadow(
                            color: Colors.black.withValues(alpha: 0.1),
                            blurRadius: 8,
                            offset: const Offset(0, 3),
                          ),
                        ],
                      ),
                      child: Icon(
                        isSpeaking
                            ? Icons.stop
                            : (isListening ? Icons.check : Icons.send),
                        color: Colors.white,
                        size: 24,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// ============================================================
// ROBOT WIDGET WITH DYNAMIC SPEAKING & LISTENING ANIMATIONS
// ============================================================

class RobotWidget extends StatelessWidget {
  final Animation<double> robotAnimation;
  final Animation<double> speakingAnimation;
  final bool isSpeaking;
  final bool isThinking;
  final bool isListening;
  final VoidCallback? onTap;

  const RobotWidget({
    super.key,
    required this.robotAnimation,
    required this.speakingAnimation,
    required this.isSpeaking,
    required this.isThinking,
    required this.isListening,
    this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: Listenable.merge([robotAnimation, speakingAnimation]),
      builder: (context, child) {
        // Dynamic movement depending on state
        final double movement = isSpeaking
            ? robotAnimation.value * 14
            : isListening
                ? robotAnimation.value * 8
                : isThinking
                    ? robotAnimation.value * 7
                    : robotAnimation.value * 4;

        // Dynamic scale
        final double scale = isSpeaking
            ? 1.0 + robotAnimation.value * 0.04
            : isListening
                ? 1.0 + robotAnimation.value * 0.025
                : isThinking
                    ? 1.0 + robotAnimation.value * 0.02
                    : 1.0 + robotAnimation.value * 0.012;

        return GestureDetector(
          onTap: onTap,
          child: Stack(
            alignment: Alignment.center,
            clipBehavior: Clip.none,
            children: [
              // ==========================================
              // 1. SPEAKING PULSATING GLOW & SOUNDWAVE RINGS
              // ==========================================
              if (isSpeaking) ...[
                // Outer Radial Glow Halo
                Container(
                  width: 320,
                  height: 320,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    boxShadow: [
                      BoxShadow(
                        color: const Color(0xFF72B8A7).withValues(
                          alpha: 0.22 + speakingAnimation.value * 0.18,
                        ),
                        blurRadius: 55 + speakingAnimation.value * 25,
                        spreadRadius: 10 + speakingAnimation.value * 10,
                      ),
                    ],
                  ),
                ),

                // Pulsing Sound Wave Ring 1 (Inner expanding ripple)
                Container(
                  width: 270 + speakingAnimation.value * 25,
                  height: 270 + speakingAnimation.value * 25,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    border: Border.all(
                      color: const Color(0xFF72B8A7).withValues(
                        alpha: (1.0 - speakingAnimation.value) * 0.45,
                      ),
                      width: 3,
                    ),
                  ),
                ),

                // Pulsing Sound Wave Ring 2 (Outer expanding ripple)
                Container(
                  width: 310 + ((speakingAnimation.value + 0.5) % 1.0) * 35,
                  height: 310 + ((speakingAnimation.value + 0.5) % 1.0) * 35,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    border: Border.all(
                      color: const Color(0xFF5AA694).withValues(
                        alpha: (1.0 - ((speakingAnimation.value + 0.5) % 1.0)) * 0.35,
                      ),
                      width: 2.2,
                    ),
                  ),
                ),
              ],

              // ==========================================
              // 2. LISTENING PULSATING AURA (MIC ACTIVE)
              // ==========================================
              if (isListening) ...[
                Container(
                  width: 300,
                  height: 300,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    boxShadow: [
                      BoxShadow(
                        color: const Color(0xFFE53935).withValues(
                          alpha: 0.20 + robotAnimation.value * 0.15,
                        ),
                        blurRadius: 40 + robotAnimation.value * 20,
                        spreadRadius: 8 + robotAnimation.value * 8,
                      ),
                    ],
                  ),
                ),
                Container(
                  width: 280 + robotAnimation.value * 20,
                  height: 280 + robotAnimation.value * 20,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    border: Border.all(
                      color: const Color(0xFFE53935).withValues(
                        alpha: (1.0 - robotAnimation.value) * 0.40,
                      ),
                      width: 2.5,
                    ),
                  ),
                ),
              ],

              // ==========================================
              // 3. THINKING ORBIT RING
              // ==========================================
              if (isThinking)
                SizedBox(
                  width: 290,
                  height: 290,
                  child: CircularProgressIndicator(
                    value: 0.65 + robotAnimation.value * 0.25,
                    strokeWidth: 3,
                    color: const Color(0xFF72B8A7),
                  ),
                ),

              // ==========================================
              // 4. ROBOT IMAGE (BOUNCING & BREATHING)
              // ==========================================
              Transform.translate(
                offset: Offset(0, -movement),
                child: Transform.scale(
                  scale: scale,
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(28),
                    child: Image.asset(
                      "assets/bmo.jpg",
                      width: 260,
                      height: 260,
                      fit: BoxFit.contain,
                    ),
                  ),
                ),
              ),

              // ==========================================
              // 5. ANIMATED AUDIO EQUALIZER BARS (SPEAKING)
              // ==========================================
              if (isSpeaking)
                Positioned(
                  bottom: -10,
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.92),
                      borderRadius: BorderRadius.circular(16),
                      boxShadow: [
                        BoxShadow(
                          color: const Color(0xFF72B8A7).withValues(alpha: 0.25),
                          blurRadius: 10,
                          offset: const Offset(0, 3),
                        ),
                      ],
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: List.generate(7, (index) {
                        // Create varied bar heights using sine waves with index offsets
                        final double phase = (speakingAnimation.value * 2 * math.pi) +
                            (index * 0.85);
                        final double barHeight = 8 + (math.sin(phase).abs() * 18);

                        return Container(
                          margin: const EdgeInsets.symmetric(horizontal: 2.5),
                          width: 4.5,
                          height: barHeight,
                          decoration: BoxDecoration(
                            color: const Color(0xFF5AA694),
                            borderRadius: BorderRadius.circular(4),
                          ),
                        );
                      }),
                    ),
                  ),
                ),
            ],
          ),
        );
      },
    );
  }
}