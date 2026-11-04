// ignore_for_file: avoid_web_libraries_in_flutter, deprecated_member_use

import 'dart:async';
import 'dart:convert';
import 'dart:html' as html;
import 'dart:typed_data';
import 'dart:ui_web' as ui_web;

import 'package:flutter/material.dart';

Future<Uint8List?> captureFromWebcam(BuildContext context) async {
  html.MediaStream? stream;
  try {
    // Request webcam access
    stream = await html.window.navigator.mediaDevices?.getUserMedia({
      'video': {
        'facingMode': 'environment',
        'width': {'ideal': 1920},
        'height': {'ideal': 1080},
      },
      'audio': false,
    });
  } catch (e) {
    debugPrint("Failed to get user media: $e");
    // Fallback: try default video constraint
    try {
      stream = await html.window.navigator.mediaDevices?.getUserMedia({
        'video': true,
        'audio': false,
      });
    } catch (e2) {
      debugPrint("Webcam access denied or unavailable: $e2");
      throw Exception(
        "ക്യാമറ അനുമതി ലഭ്യമല്ല അല്ലെങ്കിൽ വെബ്‌ക്യാം കണ്ടെത്താനായില്ല. ദയവായി ബ്രൗസർ സെറ്റിങ്സിൽ ക്യാമറ അനുമതി നൽകുക.",
      );
    }
  }

  if (stream == null) {
    throw Exception("ക്യാമറ ലഭ്യമായില്ല.");
  }

  if (!context.mounted) {
    stream.getTracks().forEach((track) => track.stop());
    return null;
  }

  // Create VideoElement
  final viewId = 'webcam-capture-${DateTime.now().millisecondsSinceEpoch}';
  final videoElement = html.VideoElement()
    ..autoplay = true
    ..muted = true
    ..srcObject = stream
    ..style.width = '100%'
    ..style.height = '100%'
    ..style.objectFit = 'cover'
    ..style.borderRadius = '16px';

  ui_web.platformViewRegistry.registerViewFactory(
    viewId,
    (int id) => videoElement,
  );

  final Uint8List? capturedBytes = await showDialog<Uint8List>(
    context: context,
    barrierDismissible: false,
    builder: (dialogCtx) {
      return Dialog(
        backgroundColor: const Color(0xFF142427),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(24)),
        insetPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 24),
        child: Container(
          width: 580,
          constraints: const BoxConstraints(maxHeight: 650),
          padding: const EdgeInsets.all(20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              // Header
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  const Row(
                    children: [
                      Icon(Icons.camera_alt_rounded, color: Color(0xFF72B8A7), size: 24),
                      SizedBox(width: 10),
                      Text(
                        "മരുന്ന് ഫോട്ടോ എടുക്കുക",
                        style: TextStyle(
                          color: Colors.white,
                          fontSize: 18,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                    ],
                  ),
                  IconButton(
                    icon: const Icon(Icons.close_rounded, color: Colors.white70),
                    onPressed: () => Navigator.of(dialogCtx).pop(null),
                  ),
                ],
              ),
              const SizedBox(height: 6),
              const Text(
                "മരുന്നിന്റെ പേര് വ്യക്തമായി കാണുന്ന രീതിയിൽ വെബ്‌ക്യാമിന് മുന്നിൽ കാണിക്കുക.",
                style: TextStyle(color: Color(0xFFB0BEC5), fontSize: 13),
              ),
              const SizedBox(height: 16),

              // Viewfinder
              Flexible(
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(16),
                  child: Container(
                    height: 380,
                    width: double.infinity,
                    color: Colors.black,
                    child: Stack(
                      alignment: Alignment.center,
                      children: [
                        HtmlElementView(viewType: viewId),
                        // Viewfinder guide border
                        Container(
                          margin: const EdgeInsets.all(24),
                          decoration: BoxDecoration(
                            border: Border.all(
                              color: const Color(0xFF72B8A7).withValues(alpha: 0.6),
                              width: 2,
                            ),
                            borderRadius: BorderRadius.circular(12),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
              const SizedBox(height: 20),

              // Action Buttons
              Row(
                children: [
                  Expanded(
                    child: OutlinedButton(
                      style: OutlinedButton.styleFrom(
                        side: const BorderSide(color: Colors.white38),
                        foregroundColor: Colors.white70,
                        padding: const EdgeInsets.symmetric(vertical: 14),
                        shape: RoundedRectangleBorder(
                          borderRadius: BorderRadius.circular(14),
                        ),
                      ),
                      onPressed: () => Navigator.of(dialogCtx).pop(null),
                      child: const Text("റദ്ദാക്കുക (Cancel)", style: TextStyle(fontSize: 15)),
                    ),
                  ),
                  const SizedBox(width: 14),
                  Expanded(
                    flex: 2,
                    child: ElevatedButton.icon(
                      style: ElevatedButton.styleFrom(
                        backgroundColor: const Color(0xFF5AA694),
                        foregroundColor: Colors.white,
                        padding: const EdgeInsets.symmetric(vertical: 14),
                        shape: RoundedRectangleBorder(
                          borderRadius: BorderRadius.circular(14),
                        ),
                        elevation: 4,
                      ),
                      icon: const Icon(Icons.camera_rounded, size: 22),
                      label: const Text(
                        "ഫോട്ടോ എടുക്കുക (Capture)",
                        style: TextStyle(fontSize: 15, fontWeight: FontWeight.bold),
                      ),
                      onPressed: () {
                        try {
                          final width = videoElement.videoWidth > 0 ? videoElement.videoWidth : 1280;
                          final height = videoElement.videoHeight > 0 ? videoElement.videoHeight : 720;
                          final canvas = html.CanvasElement(width: width, height: height);
                          canvas.context2D.drawImage(videoElement, 0, 0);
                          final dataUrl = canvas.toDataUrl('image/jpeg', 0.92);
                          final base64Data = dataUrl.split(',').last;
                          final bytes = base64Decode(base64Data);
                          Navigator.of(dialogCtx).pop(bytes);
                        } catch (err) {
                          debugPrint("Snapshot capture error: $err");
                          Navigator.of(dialogCtx).pop(null);
                        }
                      },
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      );
    },
  );

  // Stop camera tracks once dialog is closed
  try {
    stream.getTracks().forEach((track) => track.stop());
  } catch (_) {}

  return capturedBytes;
}
