import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';

import '../services/emergency_location_service.dart';
import '../services/local_storage_service.dart';

/// Elderly-Friendly Emergency SOS Confirmation & Action Dialog
class EmergencySosDialog extends StatefulWidget {
  final String elderId;
  final String elderName;
  final String token;
  final String baseUrl;
  final String? caregiverName;
  final String? caregiverPhone;
  final Future<void> Function(String text, {String? audioUrl}) onPlaySpeech;
  final http.Client? httpClient;

  const EmergencySosDialog({
    super.key,
    required this.elderId,
    required this.elderName,
    required this.token,
    required this.baseUrl,
    this.caregiverName,
    this.caregiverPhone,
    required this.onPlaySpeech,
    this.httpClient,
  });

  static Future<void> show(
    BuildContext context, {
    required String elderId,
    required String elderName,
    required String token,
    required String baseUrl,
    String? caregiverName,
    String? caregiverPhone,
    required Future<void> Function(String text, {String? audioUrl}) onPlaySpeech,
    http.Client? httpClient,
  }) {
    return showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => EmergencySosDialog(
        elderId: elderId,
        elderName: elderName,
        token: token,
        baseUrl: baseUrl,
        caregiverName: caregiverName,
        caregiverPhone: caregiverPhone,
        onPlaySpeech: onPlaySpeech,
        httpClient: httpClient,
      ),
    );
  }

  @override
  State<EmergencySosDialog> createState() => _EmergencySosDialogState();
}

enum SosDeliveryState {
  initial,
  sending,
  delivered,
  offlineQueued,
  cancelled,
}

class _EmergencySosDialogState extends State<EmergencySosDialog> {
  SosDeliveryState _deliveryState = SosDeliveryState.initial;
  String? _alertId;
  String? _statusMessage;
  bool _isCancelling = false;

  Future<void> _makePhoneCall(String phoneNumber) async {
    final cleanNumber = phoneNumber.replaceAll(RegExp(r'[^\d+]'), '');
    if (cleanNumber.isEmpty) return;

    final Uri phoneUri = Uri(scheme: 'tel', path: cleanNumber);
    try {
      if (await canLaunchUrl(phoneUri)) {
        await launchUrl(phoneUri);
      } else {
        await launchUrl(phoneUri, mode: LaunchMode.externalApplication);
      }
    } catch (e) {
      debugPrint("Error initiating phone call: $e");
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text("വിളിക്കാൻ കഴിഞ്ഞില്ല: $phoneNumber"),
            backgroundColor: Colors.redAccent,
          ),
        );
      }
    }
  }

  Future<void> _sendSosAlert() async {
    setState(() {
      _deliveryState = SosDeliveryState.sending;
      _statusMessage = "സഹായ സന്ദേശം തയ്യാറാക്കുന്നു...";
    });

    final now = DateTime.now().toUtc();
    final clientTimestamp = now.toIso8601String();
    final localId = 'sos_${widget.elderId}_${now.millisecondsSinceEpoch}';
    _alertId = localId;

    // 1. Obtain location if available and permitted
    Map<String, double>? locationData;
    try {
      locationData = await EmergencyLocationService.getCurrentLocation();
    } catch (e) {
      debugPrint("Error fetching location: $e");
    }

    // 2. Persist locally to SQLite & SharedPreferences as pending FIRST
    await LocalStorageService.saveEmergencyAlertLocally(
      id: localId,
      elderId: widget.elderId,
      elderName: widget.elderName,
      timestamp: clientTimestamp,
      latitude: locationData?['latitude'],
      longitude: locationData?['longitude'],
      accuracy: locationData?['accuracy'],
      emergencyContact: widget.caregiverPhone,
      caregiverName: widget.caregiverName,
      caregiverPhone: widget.caregiverPhone,
      notes: "Elder activated Emergency SOS button",
      syncStatus: 'pending',
    );

    // 3. Dispatch to FastAPI backend
    final client = widget.httpClient ?? http.Client();
    try {
      final payload = <String, dynamic>{
        'elder_id': widget.elderId,
        'client_timestamp': clientTimestamp,
        'notes': "Elder triggered SOS alert from home screen",
      };

      if (locationData != null) {
        payload['location'] = {
          'latitude': locationData['latitude'],
          'longitude': locationData['longitude'],
          'accuracy': locationData['accuracy'],
        };
      }

      final response = await client.post(
        Uri.parse('${widget.baseUrl}/api/emergency/sos'),
        headers: {
          'Content-Type': 'application/json',
          if (widget.token.isNotEmpty) 'Authorization': 'Bearer ${widget.token}',
        },
        body: jsonEncode(payload),
      ).timeout(const Duration(seconds: 15));

      if (response.statusCode == 200 || response.statusCode == 201) {
        final data = jsonDecode(utf8.decode(response.bodyBytes));
        final serverAlertId = data['alert']?['id']?.toString() ?? localId;
        _alertId = serverAlertId;

        // Mark as synced locally
        await LocalStorageService.markEmergencyAlertSynced(localId, serverAlertId: serverAlertId);

        if (mounted) {
          setState(() {
            _deliveryState = SosDeliveryState.delivered;
            _statusMessage = "സഹായ സന്ദേശം വിജയകരമായി കെയർഗിവർക്ക് എത്തിച്ചു!";
          });
        }

        // Voice confirmation in neutral Malayalam (isolated so audio player glitches never mark alert offline)
        final spokenMessage = data['spoken_message'] ?? data['spoken_text'] ??
            "സഹായത്തിനായുള്ള സന്ദേശം കെയർഗിവർക്ക് അയച്ചിട്ടുണ്ട്. പേടിക്കേണ്ടതില്ല, ഉടൻ തന്നെ സഹായമെത്തും.";
        final audioUrl = data['audio_url'];
        try {
          await widget.onPlaySpeech(spokenMessage, audioUrl: audioUrl);
        } catch (speechErr) {
          debugPrint("Emergency SOS speech playback notice: $speechErr");
        }
      } else {
        throw Exception("Server returned ${response.statusCode}");
      }
    } catch (e) {
      debugPrint("Emergency SOS network delivery failure: $e");
      // NEVER claim delivered when offline or failed!
      if (mounted) {
        setState(() {
          _deliveryState = SosDeliveryState.offlineQueued;
          _statusMessage = "ഇന്റർനെറ്റ് ലഭ്യമല്ല. സന്ദേശം ഫോണിൽ സുരക്ഷിതമായി സൂക്ഷിച്ചിട്ടുണ്ട്. നേരിട്ട് വിളിക്കുക!";
        });
      }

      // Voice guidance for offline fallback
      await widget.onPlaySpeech(
        "ഇന്റർനെറ്റ് കണക്ഷൻ ഇല്ലാത്തതിനാൽ സന്ദേശം ക്യൂവിൽ വെച്ചിരിക്കുന്നു. ദയവായി ഫോൺ വഴി നേരിട്ട് വിളിക്കുക.",
      );
    } finally {
      if (widget.httpClient == null) {
        client.close();
      }
    }
  }

  Future<void> _cancelAlert() async {
    if (_alertId == null) {
      Navigator.of(context).pop();
      return;
    }

    setState(() => _isCancelling = true);
    final client = widget.httpClient ?? http.Client();
    try {
      await client.post(
        Uri.parse('${widget.baseUrl}/api/emergency/alerts/$_alertId/cancel'),
        headers: {
          'Content-Type': 'application/json',
          if (widget.token.isNotEmpty) 'Authorization': 'Bearer ${widget.token}',
        },
        body: jsonEncode({'elder_id': widget.elderId, 'reason': 'Cancelled by elder'}),
      ).timeout(const Duration(seconds: 5));
    } catch (e) {
      debugPrint("Cancel alert network notice: $e");
    } finally {
      if (widget.httpClient == null) client.close();
      if (mounted) {
        setState(() {
          _isCancelling = false;
          _deliveryState = SosDeliveryState.cancelled;
        });
        Navigator.of(context).pop();
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final hasCaregiverPhone = widget.caregiverPhone != null && widget.caregiverPhone!.trim().isNotEmpty;

    return Dialog(
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(28)),
      elevation: 16,
      backgroundColor: Colors.white,
      insetPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 24),
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 480),
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              // Header Icon & Status
              Center(
                child: Container(
                  width: 84,
                  height: 84,
                  decoration: BoxDecoration(
                    color: _deliveryState == SosDeliveryState.delivered
                        ? const Color(0xFFE8F5E9)
                        : _deliveryState == SosDeliveryState.offlineQueued
                            ? const Color(0xFFFFF3E0)
                            : const Color(0xFFFFEBEE),
                    shape: BoxShape.circle,
                    boxShadow: [
                      BoxShadow(
                        color: (_deliveryState == SosDeliveryState.delivered
                                ? Colors.green
                                : Colors.red)
                            .withValues(alpha: 0.25),
                        blurRadius: 18,
                        spreadRadius: 2,
                      ),
                    ],
                  ),
                  child: Icon(
                    _deliveryState == SosDeliveryState.delivered
                        ? Icons.check_circle_rounded
                        : _deliveryState == SosDeliveryState.offlineQueued
                            ? Icons.wifi_off_rounded
                            : Icons.emergency_rounded,
                    size: 48,
                    color: _deliveryState == SosDeliveryState.delivered
                        ? const Color(0xFF2E7D32)
                        : _deliveryState == SosDeliveryState.offlineQueued
                            ? const Color(0xFFE65100)
                            : const Color(0xFFD32F2F),
                  ),
                ),
              ),
              const SizedBox(height: 18),

              // Malayalam Headline
              Text(
                _deliveryState == SosDeliveryState.delivered
                    ? "സഹായ സന്ദേശം എത്തിച്ചു!\n(SOS Alert Sent)"
                    : _deliveryState == SosDeliveryState.offlineQueued
                        ? "ഓഫ്‌ലൈൻ സന്ദേശം\n(Offline - Alert Queued)"
                        : "അടിയന്തര സഹായം വേണമോ?\n(Need Emergency SOS?)",
                textAlign: TextAlign.center,
                style: const TextStyle(
                  fontSize: 22,
                  fontWeight: FontWeight.bold,
                  color: Color(0xFF1B3B36),
                  height: 1.3,
                ),
              ),
              const SizedBox(height: 12),

              // Explanatory Text
              Text(
                _deliveryState == SosDeliveryState.delivered
                    ? "കെയർഗിവറുടെ ഡാഷ്‌ബോർഡിൽ അടിയന്തര അറിയിപ്പ് നൽകിയിട്ടുണ്ട്. പേടിക്കേണ്ടതില്ല, സഹായം ഉടൻ എത്തും."
                    : _deliveryState == SosDeliveryState.offlineQueued
                        ? "ഇന്റർനെറ്റ് ഇല്ലാത്തതിനാൽ സന്ദേശം ഫോണിൽ സേവ് ചെയ്തു. കണക്ഷൻ വരുമ്പോൾ തനിയെ അയക്കും. വേഗത്തിൽ സഹായം ലഭിക്കാൻ താഴെ കാണുന്ന നമ്പറിലേക്ക് വിളിക്കുക."
                        : "ഈ ബട്ടൺ അമർത്തിയാൽ നിങ്ങളുടെ കെയർഗിവർക്ക് ഉടനടി അടിയന്തര സന്ദേശം എത്തുന്നതാണ്.",
                textAlign: TextAlign.center,
                style: const TextStyle(
                  fontSize: 16,
                  color: Color(0xFF455A64),
                  height: 1.4,
                ),
              ),
              const SizedBox(height: 24),

              // Status Banner (if sending or complete)
              if (_statusMessage != null) ...[
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
                  decoration: BoxDecoration(
                    color: _deliveryState == SosDeliveryState.delivered
                        ? const Color(0xFFE8F5E9)
                        : _deliveryState == SosDeliveryState.offlineQueued
                            ? const Color(0xFFFFF3E0)
                            : const Color(0xFFF5F5F5),
                    borderRadius: BorderRadius.circular(14),
                    border: Border.all(
                      color: _deliveryState == SosDeliveryState.delivered
                          ? const Color(0xFFA5D6A7)
                          : _deliveryState == SosDeliveryState.offlineQueued
                              ? const Color(0xFFFFCC80)
                              : Colors.grey.shade300,
                    ),
                  ),
                  child: Row(
                    children: [
                      if (_deliveryState == SosDeliveryState.sending)
                        const SizedBox(
                          width: 20,
                          height: 20,
                          child: CircularProgressIndicator(strokeWidth: 2, color: Color(0xFFD32F2F)),
                        )
                      else
                        Icon(
                          _deliveryState == SosDeliveryState.delivered
                              ? Icons.verified_rounded
                              : Icons.info_outline_rounded,
                          size: 20,
                          color: _deliveryState == SosDeliveryState.delivered
                              ? const Color(0xFF2E7D32)
                              : const Color(0xFFE65100),
                        ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Text(
                          _statusMessage!,
                          style: TextStyle(
                            fontSize: 14,
                            fontWeight: FontWeight.w600,
                            color: _deliveryState == SosDeliveryState.delivered
                                ? const Color(0xFF1B5E20)
                                : _deliveryState == SosDeliveryState.offlineQueued
                                    ? const Color(0xFFBF360C)
                                    : Colors.black87,
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 20),
              ],

              // DIRECT CALL OPTION (High priority for emergencies)
              if (hasCaregiverPhone) ...[
                SizedBox(
                  height: 56,
                  child: ElevatedButton.icon(
                    key: const Key('sos_call_caregiver_button'),
                    onPressed: () => _makePhoneCall(widget.caregiverPhone!),
                    style: ElevatedButton.styleFrom(
                      backgroundColor: const Color(0xFF2E7D32),
                      foregroundColor: Colors.white,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                      elevation: 3,
                    ),
                    icon: const Icon(Icons.phone_in_talk_rounded, size: 26),
                    label: Text(
                      "കെയർഗിവറെ വിളിക്കുക\n(${widget.caregiverPhone})",
                      textAlign: TextAlign.center,
                      style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
                    ),
                  ),
                ),
                const SizedBox(height: 12),
              ] else ...[
                Container(
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: const Color(0xFFFFFDE7),
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(color: const Color(0xFFFFF59D)),
                  ),
                  child: const Row(
                    children: [
                      Icon(Icons.phone_missed_rounded, color: Color(0xFFF57F17), size: 22),
                      SizedBox(width: 10),
                      Expanded(
                        child: Text(
                          "കെയർഗിവറുടെ ഫോൺ നമ്പർ ചേർത്തിട്ടില്ല (Emergency contact not set in profile)",
                          style: TextStyle(fontSize: 13, color: Color(0xFF5D4037)),
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 12),
              ],

              // PRIMARY ACTION: SEND SOS (Only if not already delivered)
              if (_deliveryState == SosDeliveryState.initial || _deliveryState == SosDeliveryState.offlineQueued) ...[
                SizedBox(
                  height: 60,
                  child: ElevatedButton.icon(
                    key: const Key('confirm_send_sos_button'),
                    onPressed: _deliveryState == SosDeliveryState.sending ? null : _sendSosAlert,
                    style: ElevatedButton.styleFrom(
                      backgroundColor: const Color(0xFFD32F2F),
                      foregroundColor: Colors.white,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                      elevation: 4,
                    ),
                    icon: _deliveryState == SosDeliveryState.sending
                        ? const SizedBox(
                            width: 24,
                            height: 24,
                            child: CircularProgressIndicator(strokeWidth: 2.5, color: Colors.white),
                          )
                        : const Icon(Icons.notification_important_rounded, size: 28),
                    label: Text(
                      _deliveryState == SosDeliveryState.offlineQueued
                          ? "വീണ്ടും ശ്രമിക്കുക (Retry Send SOS)"
                          : "അതെ, സന്ദേശം അയക്കുക (Yes, Send SOS)",
                      style: const TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
                    ),
                  ),
                ),
                const SizedBox(height: 12),
              ],

              // CANCEL / DISMISS BUTTON
              SizedBox(
                height: 52,
                child: OutlinedButton(
                  key: const Key('cancel_sos_dialog_button'),
                  onPressed: _isCancelling
                      ? null
                      : () {
                          if (_deliveryState == SosDeliveryState.delivered && _alertId != null) {
                            _cancelAlert();
                          } else {
                            Navigator.of(context).pop();
                          }
                        },
                  style: OutlinedButton.styleFrom(
                    foregroundColor: const Color(0xFF546E7A),
                    side: BorderSide(color: Colors.grey.shade400, width: 1.5),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                  ),
                  child: Text(
                    _deliveryState == SosDeliveryState.delivered
                        ? (_isCancelling ? "റദ്ദാക്കുന്നു..." : "അപകടമില്ല, റദ്ദാക്കുക (Cancel Alert)")
                        : "വേണ്ട, റദ്ദാക്കുക (Cancel)",
                    style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
