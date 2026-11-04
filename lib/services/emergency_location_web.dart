// ignore_for_file: avoid_web_libraries_in_flutter, deprecated_member_use

import 'dart:async';
import 'dart:html' as html;
import 'package:flutter/foundation.dart';

Future<Map<String, double>?> getCurrentLocation() async {
  try {
    final geolocation = html.window.navigator.geolocation;
    final completer = Completer<Map<String, double>?>();
    // Fast 4-second timeout so emergency alert is never delayed
    final timer = Timer(const Duration(seconds: 4), () {
      if (!completer.isCompleted) {
        completer.complete(null);
      }
    });

    geolocation.getCurrentPosition(
      enableHighAccuracy: true,
      timeout: const Duration(seconds: 4),
      maximumAge: const Duration(minutes: 1),
    ).then((pos) {
      timer.cancel();
      if (!completer.isCompleted) {
        final coords = pos.coords;
        if (coords != null && coords.latitude != null && coords.longitude != null) {
          completer.complete({
            'latitude': coords.latitude!.toDouble(),
            'longitude': coords.longitude!.toDouble(),
            'accuracy': coords.accuracy?.toDouble() ?? 0.0,
          });
        } else {
          completer.complete(null);
        }
      }
    }).catchError((e) {
      timer.cancel();
      debugPrint("Web geolocation error: $e");
      if (!completer.isCompleted) {
        completer.complete(null);
      }
    });

    return await completer.future;
  } catch (e) {
    debugPrint("Emergency geolocation exception: $e");
    return null;
  }
}
