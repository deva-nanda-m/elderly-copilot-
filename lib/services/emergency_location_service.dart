import 'emergency_location_stub.dart'
    if (dart.library.html) 'emergency_location_web.dart' as loc_impl;

class EmergencyLocationService {
  /// Asynchronously fetches current coordinates, or null if denied/unsupported/timed out.
  static Future<Map<String, double>?> getCurrentLocation() {
    return loc_impl.getCurrentLocation();
  }
}
