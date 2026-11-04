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
import 'screens/medication_reminder_dialog.dart';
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

  ChatMessage({
    String? id,
    String? elderId,
    String? sessionId,
    required this.text,
    required this.isUser,
    this.audioUrl,
    DateTime? timestamp,
    this.syncStatus = 'synced',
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

  const ElderCareHome({
    super.key,
    required this.session,
    required this.onLogout,
  });

  @override
  State<ElderCareHome> createState() => _ElderCareHomeState();
}

// ============================================================
// HOME SCREEN STATE
// ============================================================

class _ElderCareHomeState extends State<ElderCareHome>
    with TickerProviderStateMixin {
  // ----------------------------------------------------------
  // CONTROLLERS
  // ----------------------------------------------------------

  final TextEditingController messageController = TextEditingController();
  final ScrollController scrollController = ScrollController();

  // Audio & Voice engines
  final AudioPlayer audioPlayer = AudioPlayer();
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
  late final String sessionId;

  // ----------------------------------------------------------
  // STEP 3: PERSISTENCE & SYNC STATES
  // ----------------------------------------------------------

  bool isLoadingEarlier = false;
  bool hasEarlierMessages = true;
  String? offlineNotice;
  ChatMessage? pendingRetryMessage;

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

    await LocalStorageService.saveChatMessage(
      id: userMsg.id,
      elderId: userMsg.elderId,
      sessionId: userMsg.sessionId,
      role: 'user',
      text: userMsg.text,
      timestamp: userMsg.timestamp,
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

        final botMsgId = 'msg_${elderId}_${DateTime.now().millisecondsSinceEpoch}_b';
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
          role: 'model',
          text: botMsg.text,
          audioUrl: botMsg.audioUrl,
          timestamp: botMsg.timestamp,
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
  // PROACTIVE MEDICATION REMINDERS STATE & METHODS
  // ----------------------------------------------------------

  StreamSubscription<MedicationReminderItem>? _reminderSubscription;
  bool _isShowingMedicationDialog = false;
  List<Map<String, dynamic>> activeMedications = [];

  Future<void> _initMedicationReminders() async {
    await MedicationReminderService.instance.initialize(
      onForegroundReminder: (reminder) {
        if (mounted) {
          _handleForegroundReminder(reminder);
        }
      },
      conversationBusyChecker: () => (isSpeaking || isListening || isThinking),
      activeElderIdProvider: () => elderId,
    );

    await MedicationReminderService.instance.requestPermissions();
    await _loadAndSyncMedications();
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
    if (_isShowingMedicationDialog) {
      debugPrint("[MedicationReminder] Modal dialog already active; queuing reminder ${reminder.medicineName}");
      MedicationReminderService.instance.queuePendingReminder(reminder);
      return;
    }

    if (isSpeaking || isListening || isThinking) {
      debugPrint("[MedicationReminder] Conversation busy (speaking: $isSpeaking, listening: $isListening, thinking: $isThinking). Queuing reminder: ${reminder.medicineName}");
      MedicationReminderService.instance.queuePendingReminder(reminder);
      return;
    }

    _isShowingMedicationDialog = true;
    ProactiveCareService.instance.setActiveReminder(reminder);
    debugPrint("[MedicationReminder] Foreground reminder triggered for ${reminder.medicineName} at ${reminder.scheduledTime}");

    final promptText = reminder.malayalamPrompt;
    final medSummary = reminder.medicines.length > 1
        ? reminder.medicines.map((m) => m['medicine_name']).join(', ')
        : "${reminder.medicineName} (${reminder.dosage})";

    // 1. High-contrast floating notification alert
    if (!mounted) return;
    try {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          duration: const Duration(seconds: 8),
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

    // 2. Play speech safely without race condition
    _speakReminderPrompt(promptText);

    // 3. Accessible Senior Reminder Modal with try/finally to prevent state lockout
    try {
      if (!mounted) return;
      await MedicationReminderModal.show(
        context: context,
        reminder: reminder,
        isSpeaking: isSpeaking,
        onReplaySpeech: () {
          _speakReminderPrompt(promptText);
        },
        onResponseSelected: (response) async {
          await _handleMedicationResponse(reminder, response);
        },
      );
    } catch (e) {
      debugPrint("[MedicationReminder] MedicationReminderModal show error: $e");
    } finally {
      _isShowingMedicationDialog = false;
      ProactiveCareService.instance.markReminderDelivered(reminder.reminderId);
      Future.delayed(const Duration(milliseconds: 500), () {
        if (mounted) {
          MedicationReminderService.instance.processNextPendingReminder();
        }
      });
    }
  }

  Future<void> _speakReminderPrompt(String promptText) async {
    debugPrint("[MedicationReminder] Speaking reminder prompt: $promptText");
    try {
      await playSpeech(promptText);
      debugPrint("[MedicationReminder] Reminder speech playback finished");
    } catch (e) {
      debugPrint("[MedicationReminder] Speech playback error: $e. Using local flutterTts fallback.");
      try {
        if (mounted) setState(() => isSpeaking = true);
        await flutterTts.speak(promptText);
      } catch (err) {
        debugPrint("[MedicationReminder] flutterTts fallback error: $err");
        if (mounted) setState(() => isSpeaking = false);
      }
    }
  }

  Future<void> _handleMedicationResponse(MedicationReminderItem reminder, String response) async {
    ProactiveCareService.instance.clearActiveReminder();
    await MedicationReminderService.instance.recordAdherenceResponse(
      elderId: elderId,
      item: reminder,
      response: response,
      token: token,
      baseUrl: baseUrl,
    );

    if (response == 'taken') {
      const confirmationSpeech = "മിടുക്കൻ! മരുന്ന് കഴിച്ച വിവരം ഞാൻ കുറിച്ചു വെച്ചിട്ടുണ്ട്.";
      await playSpeech(confirmationSpeech);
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
    } else if (response == 'snoozed') {
      const snoozeSpeech = "ശരി, ഞാൻ 10 മിനിറ്റ് കഴിഞ്ഞ് വീണ്ടും ഓർമ്മിപ്പിക്കാം.";
      await playSpeech(snoozeSpeech);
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
                    "10 മിനിറ്റിനുള്ളിൽ വീണ്ടും ഓർമ്മിപ്പിക്കും.",
                    style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
                  ),
                ),
              ],
            ),
          ),
        );
      }
    } else {
      const skippedSpeech = "ശരി, ഞാൻ ഇത് കുറിച്ചു വെച്ചിട്ടുണ്ട്. എന്തെങ്കിലും അസ്വസ്ഥതകൾ ഉണ്ടെങ്കിൽ ഉടൻ പറയണേ.";
      await playSpeech(skippedSpeech);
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
      }
    });

    audioPlayer.onPlayerComplete.listen((_) {
      if (!mounted) return;
      if (isSpeaking) {
        setState(() => isSpeaking = false);
      }
      speakingWaveController.stop();
      speakingWaveController.reset();

      // Drain any pending medication reminders without interrupting
      Future.delayed(const Duration(milliseconds: 350), () {
        if (mounted && !isSpeaking && !isListening && !isThinking) {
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

        // Drain any pending medication reminders without interrupting
        Future.delayed(const Duration(milliseconds: 350), () {
          if (mounted && !isSpeaking && !isListening && !isThinking) {
            MedicationReminderService.instance.processNextPendingReminder();
          }
        });
      });

      flutterTts.setCancelHandler(() {
        if (!mounted) return;
        setState(() => isSpeaking = false);
        speakingWaveController.stop();
        speakingWaveController.reset();
      });

      flutterTts.setErrorHandler((msg) {
        debugPrint("TTS fallback error: $msg");
        if (!mounted) return;
        setState(() => isSpeaking = false);
        speakingWaveController.stop();
        speakingWaveController.reset();
      });
    } catch (e) {
      debugPrint("TTS setup exception: $e");
    }
  }

  // ==========================================================
  // SPEECH TO TEXT SETUP (VOICE SPEAKING INPUT)
  // ==========================================================

  Future<void> initSpeech() async {
    try {
      final available = await speechToText.initialize(
        onError: (error) {
          debugPrint('STT Error: $error');
          if (mounted && isListening) {
            setState(() => isListening = false);
          }
        },
        onStatus: (status) {
          debugPrint('STT Status: $status');
          if (status == 'done' || status == 'notListening') {
            if (mounted && isListening) {
              setState(() => isListening = false);
              _finishVoiceInputAndSend();
            }
          }
        },
      );

      if (available) {
        final locales = await speechToText.locales();
        String selected = 'ml_IN';
        if (locales.isNotEmpty) {
          final ml = locales
              .where((l) =>
                  l.localeId.toLowerCase().startsWith('ml') ||
                  l.name.toLowerCase().contains('malayalam'))
              .firstOrNull;
          final en = locales
              .where((l) => l.localeId.toLowerCase().startsWith('en'))
              .firstOrNull;
          selected = ml?.localeId ??
              en?.localeId ??
              (locales.isNotEmpty ? locales.first.localeId : 'ml_IN');
        }
        setState(() {
          speechEnabled = true;
          speechLocaleId = selected;
        });
        debugPrint('STT initialized with locale: $speechLocaleId');
      } else {
        setState(() {
          speechEnabled = false;
        });
        debugPrint('STT not available on this platform/device');
      }
    } catch (e) {
      debugPrint('STT init exception: $e');
    }
  }

  // Safe submission of voice input that prevents duplicate sends
  void _finishVoiceInputAndSend() {
    if (isSubmittingVoice) return;
    final text = messageController.text.trim();
    if (text.isNotEmpty && !isThinking) {
      isSubmittingVoice = true;
      sendMessage().whenComplete(() {
        isSubmittingVoice = false;
      });
    }
  }

  // ==========================================================
  // TOGGLE VOICE INPUT (MICROPHONE)
  // ==========================================================

  Future<void> toggleListening() async {
    if (isListening) {
      await speechToText.stop();
      setState(() => isListening = false);
      _finishVoiceInputAndSend();
    } else {
      if (isSpeaking) {
        await stopSpeaking();
      }

      if (!speechEnabled) {
        await initSpeech();
      }

      if (speechEnabled) {
        setState(() {
          isListening = true;
        });
        messageController.clear();

        await speechToText.listen(
          onResult: (result) {
            if (!mounted) return;
            setState(() {
              messageController.text = result.recognizedWords;
            });
            // If final result is reached and valid, submit safely
            if (result.finalResult &&
                result.recognizedWords.trim().isNotEmpty) {
              speechToText.stop();
              setState(() => isListening = false);
              _finishVoiceInputAndSend();
            }
          },
          listenOptions: stt.SpeechListenOptions(
            listenMode: stt.ListenMode.dictation,
            pauseFor: const Duration(seconds: 3), // Accommodate elder pauses
            listenFor: const Duration(seconds: 45), // Generous speech window
            partialResults: true,
            localeId: speechLocaleId,
          ),
        );
      } else {
        if (!mounted) return;
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text(
              "വോയിസ് ഇൻപുട്ട് ഈ ഉപകരണത്തിൽ ലഭ്യമല്ല. ദയവായി എഴുതി ചോദിക്കൂ.",
              style: TextStyle(fontSize: 15),
            ),
            backgroundColor: Color(0xFF4D8F80),
            duration: Duration(seconds: 3),
          ),
        );
      }
    }
  }

  // ==========================================================
  // SEND MESSAGE TO BACKEND
  // ==========================================================

  Future<void> sendMessage({ChatMessage? retryMsg}) async {
    if (isThinking) return;

    if (retryMsg == null && _selectedImageBytes != null) {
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
        : messageController.text.trim();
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
        );

    // 1. SAVE USER MESSAGE TO SQLITE BEFORE NETWORK REQUEST
    await LocalStorageService.saveChatMessage(
      id: userMsg.id,
      elderId: userMsg.elderId,
      sessionId: userMsg.sessionId,
      role: 'user',
      text: userMsg.text,
      timestamp: userMsg.timestamp,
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

    // Check if user input is an adherence acknowledgement to an active/due medication reminder
    final proactiveAck = await ProactiveCareService.instance.processSpeechInput(
      elderId: elderId,
      userSpeech: text,
      token: token,
      baseUrl: baseUrl,
    );

    if (proactiveAck != null) {
      final replyText = proactiveAck['response']?.toString() ?? "ശരി, ഞാൻ കുറിച്ചു വെച്ചിട്ടുണ്ട്.";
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
        syncStatus: 'synced',
      );
      if (mounted) {
        setState(() {
          messages.add(assistantMsg);
          isThinking = false;
        });
        scrollToBottom();
        await playSpeech(replyText);
      }
      return;
    }

    try {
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

          // Speak the response using the synchronized TTS engine
          await playSpeech(reply, audioUrl: audioUrl);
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

  Future<void> playSpeech(String text, {String? audioUrl}) async {
    final cleanText = _sanitizeResponseText(text)
        .replaceAll(RegExp(r'[*_#`~>\[\]\(\)\{\}\\"\/]'), '')
        .replaceAll(RegExp(r'\s+'), ' ')
        .trim();

    if (cleanText.isEmpty) return;

    final thisToken = ++_speechToken;
    debugPrint("[MedicationReminder] playSpeech started (token: $thisToken): $cleanText");

    // Safely stop any ongoing speech synthesis
    try {
      await flutterTts.stop();
    } catch (_) {}

    // If another speech action started, bail out cleanly
    if (_speechToken != thisToken) return;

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

      if (_speechToken != thisToken) return;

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
      if (_speechToken != thisToken) return;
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
      }
    }
  }

  // ==========================================================
  // STOP SPEAKING
  // ==========================================================

  Future<void> stopSpeaking() async {
    _speechToken++; // Invalidate any pending or resolving play calls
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
        if (mounted && !isSpeaking && !isListening && !isThinking) {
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
    _speechToken++;
    _reminderSubscription?.cancel();
    MedicationReminderService.instance.stopEvaluator();
    robotController.dispose();
    speakingWaveController.dispose();
    messageController.dispose();
    scrollController.dispose();
    audioPlayer.dispose();
    flutterTts.stop();
    speechToText.stop();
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
                    onTap: toggleListening,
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