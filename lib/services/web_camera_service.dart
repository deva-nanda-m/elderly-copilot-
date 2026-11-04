import 'dart:typed_data';
import 'package:flutter/material.dart';

import 'web_camera_stub.dart'
    if (dart.library.html) 'web_camera_html.dart' as web_cam;

class WebCameraService {
  static Future<Uint8List?> captureFromWebcam(BuildContext context) {
    return web_cam.captureFromWebcam(context);
  }
}
