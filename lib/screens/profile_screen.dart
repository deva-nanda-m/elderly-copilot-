import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import '../services/local_storage_service.dart';

/// Elderly-friendly Account/Profile & Caregiver Details Screen.
/// Designed specifically for senior accessibility:
/// - Large readable fonts (18-24px)
/// - Generous touch targets (min 52px height)
/// - High contrast, soothing senior-friendly color palette
/// - Explicit Malayalam + English bilingual labels
/// - Offline-first architecture with automatic sync queue
class ProfileScreen extends StatefulWidget {
  final Map<String, String> session;
  final String baseUrl;
  final http.Client? httpClient;
  final VoidCallback? onProfileUpdated;

  final Map<String, dynamic>? initialProfile;

  const ProfileScreen({
    super.key,
    required this.session,
    this.initialProfile,
    this.baseUrl = 'http://127.0.0.1:8000',
    this.httpClient,
    this.onProfileUpdated,
  });

  @override
  State<ProfileScreen> createState() => _ProfileScreenState();
}

class _ProfileScreenState extends State<ProfileScreen> {
  late String _elderId;
  late String _token;
  bool _isLoading = true;
  bool _isSaving = false;
  Map<String, dynamic> _profile = {};

  @override
  void initState() {
    super.initState();
    _elderId = widget.session['elder_id'] ?? '';
    _token = widget.session['token'] ?? '';
    if (widget.initialProfile != null) {
      _profile = Map<String, dynamic>.from(widget.initialProfile!);
      _isLoading = false;
    } else if (widget.session.isNotEmpty) {
      _profile = Map<String, dynamic>.from(widget.session);
      _isLoading = false;
    }
    _loadProfileData();
  }

  Future<void> _loadProfileData() async {
    if (_profile.isEmpty) {
      setState(() => _isLoading = true);
    }

    // 1. First load local SQLite/Preferences cache for immediate response
    final localData = await LocalStorageService.getElderProfileLocally(_elderId);
    if (mounted) {
      setState(() {
        _profile = Map<String, dynamic>.from(localData);
      });
    }

    // 2. Fetch latest from server if token is present
    if (_token.isNotEmpty) {
      try {
        final serverData = await LocalStorageService.fetchServerProfile(
          baseUrl: widget.baseUrl,
          token: _token,
          httpClient: widget.httpClient,
        );
        if (serverData != null && mounted) {
          setState(() {
            _profile = Map<String, dynamic>.from(serverData);
          });
        }
      } catch (e) {
        debugPrint('ProfileScreen fetch server profile notice: $e');
      }
    }

    if (mounted) {
      setState(() => _isLoading = false);
    }
  }

  // ---------------------------------------------------------------------------
  // GENDER DISPLAY HELPER
  // ---------------------------------------------------------------------------

  String _formatGender(String? gender) {
    if (gender == null || gender.isEmpty || gender == 'unset') {
      return 'സെറ്റ് ചെയ്തിട്ടില്ല (Not Set)';
    }
    switch (gender.toLowerCase()) {
      case 'male':
        return 'പുരുഷൻ (Male)';
      case 'female':
        return 'സ്ത്രീ (Female)';
      case 'other':
        return 'മറ്റുള്ളവ (Other)';
      case 'prefer_not_to_say':
        return 'പറയാൻ താല്പര്യമില്ല (Prefer not to say)';
      default:
        return gender;
    }
  }

  // ---------------------------------------------------------------------------
  // EDIT ELDER PROFILE DIALOG / MODAL
  // ---------------------------------------------------------------------------

  void _showEditProfileDialog() {
    final nameCtrl = TextEditingController(text: _profile['name']?.toString() ?? widget.session['name'] ?? '');
    final dobCtrl = TextEditingController(text: _profile['date_of_birth']?.toString() ?? '');
    final ageCtrl = TextEditingController(
        text: _profile['age'] != null ? _profile['age'].toString() : '');
    final phoneCtrl = TextEditingController(text: _profile['phone_number']?.toString() ?? '');
    final addressCtrl = TextEditingController(text: _profile['address']?.toString() ?? '');

    String? selectedGender = _profile['gender']?.toString();
    if (selectedGender == '' || selectedGender == 'unset') {
      selectedGender = null;
    }

    String selectedLanguage = _profile['preferred_language']?.toString() ?? 'ml';

    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (sheetCtx) {
        return StatefulBuilder(
          builder: (context, setModalState) {
            return Container(
              height: MediaQuery.of(context).size.height * 0.90,
              decoration: const BoxDecoration(
                color: Color(0xFFF4F8F6),
                borderRadius: BorderRadius.vertical(top: Radius.circular(28)),
              ),
              child: Column(
                children: [
                  // Handle bar
                  Container(
                    margin: const EdgeInsets.symmetric(vertical: 12),
                    width: 48,
                    height: 5,
                    decoration: BoxDecoration(
                      color: Colors.black26,
                      borderRadius: BorderRadius.circular(3),
                    ),
                  ),

                  // Modal Header
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 8),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        const Row(
                          children: [
                            Icon(Icons.edit_note_rounded, color: Color(0xFF00796B), size: 30),
                            SizedBox(width: 10),
                            Text(
                              "പ്രൊഫൈൽ മാറ്റുക\n(Edit Profile)",
                              style: TextStyle(
                                fontSize: 20,
                                fontWeight: FontWeight.bold,
                                color: Color(0xFF315D54),
                              ),
                            ),
                          ],
                        ),
                        IconButton(
                          icon: const Icon(Icons.close, size: 28, color: Color(0xFF315D54)),
                          onPressed: () => Navigator.of(sheetCtx).pop(),
                        ),
                      ],
                    ),
                  ),
                  const Divider(height: 1),

                  // Form body
                  Expanded(
                    child: ListView(
                      padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 16),
                      children: [
                        // Full Name Field
                        _buildInputField(
                          controller: nameCtrl,
                          label: "പൂർണ്ണമായ പേര് (Full Name) *",
                          hintText: "നിങ്ങളുടെ പേര് നൽകുക",
                          icon: Icons.person_outline,
                        ),
                        const SizedBox(height: 20),

                        // Gender Field (Elder-friendly card with options)
                        const Text(
                          "ലിംഗം (Gender)",
                          style: TextStyle(
                            fontSize: 18,
                            fontWeight: FontWeight.bold,
                            color: Color(0xFF315D54),
                          ),
                        ),
                        const SizedBox(height: 4),
                        const Text(
                          "കുഞ്ചു നിങ്ങളെ എങ്ങനെ ആദരവോടെ അഭിസംബോധന ചെയ്യണമെന്ന് ഇത് തീരുമാനിക്കുന്നു.",
                          style: TextStyle(fontSize: 14, color: Colors.black54),
                        ),
                        const SizedBox(height: 12),

                        // Gender selection chips/radios
                        Wrap(
                          spacing: 10,
                          runSpacing: 10,
                          children: [
                            _buildGenderOption(
                              label: "പുരുഷൻ (Male)",
                              value: "male",
                              selected: selectedGender == "male",
                              onTap: () => setModalState(() => selectedGender = "male"),
                            ),
                            _buildGenderOption(
                              label: "സ്ത്രീ (Female)",
                              value: "female",
                              selected: selectedGender == "female",
                              onTap: () => setModalState(() => selectedGender = "female"),
                            ),
                            _buildGenderOption(
                              label: "മറ്റുള്ളവ (Other)",
                              value: "other",
                              selected: selectedGender == "other",
                              onTap: () => setModalState(() => selectedGender = "other"),
                            ),
                            _buildGenderOption(
                              label: "പറയാൻ താല്പര്യമില്ല (Prefer not to say)",
                              value: "prefer_not_to_say",
                              selected: selectedGender == "prefer_not_to_say",
                              onTap: () => setModalState(() => selectedGender = "prefer_not_to_say"),
                            ),
                            _buildGenderOption(
                              label: "ഒഴിവാക്കുക (Clear / Unset)",
                              value: null,
                              selected: selectedGender == null,
                              onTap: () => setModalState(() => selectedGender = null),
                            ),
                          ],
                        ),
                        const SizedBox(height: 24),

                        // Date of Birth & Age Row
                        Row(
                          children: [
                            Expanded(
                              flex: 3,
                              child: _buildInputField(
                                controller: dobCtrl,
                                label: "ജനനത്തീയതി (Date of Birth)",
                                hintText: "YYYY-MM-DD",
                                icon: Icons.cake_outlined,
                                keyboardType: TextInputType.datetime,
                              ),
                            ),
                            const SizedBox(width: 12),
                            Expanded(
                              flex: 2,
                              child: _buildInputField(
                                controller: ageCtrl,
                                label: "പ്രായം (Age)",
                                hintText: "e.g. 72",
                                icon: Icons.calendar_today_outlined,
                                keyboardType: TextInputType.number,
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 20),

                        // Phone Number
                        _buildInputField(
                          controller: phoneCtrl,
                          label: "ഫോൺ നമ്പർ (Phone Number)",
                          hintText: "10 അക്ക ഫോൺ നമ്പർ",
                          icon: Icons.phone_outlined,
                          keyboardType: TextInputType.phone,
                        ),
                        const SizedBox(height: 20),

                        // Preferred Language dropdown
                        const Text(
                          "സംസാരിക്കേണ്ട ഭാഷ (Preferred Language)",
                          style: TextStyle(
                            fontSize: 17,
                            fontWeight: FontWeight.bold,
                            color: Color(0xFF315D54),
                          ),
                        ),
                        const SizedBox(height: 8),
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
                          decoration: BoxDecoration(
                            color: Colors.white,
                            borderRadius: BorderRadius.circular(14),
                            border: Border.all(color: const Color(0xFFB2DFDB), width: 1.5),
                          ),
                          child: DropdownButtonHideUnderline(
                            child: DropdownButton<String>(
                              value: selectedLanguage,
                              isExpanded: true,
                              icon: const Icon(Icons.arrow_drop_down, color: Color(0xFF00796B), size: 30),
                              items: const [
                                DropdownMenuItem(
                                  value: 'ml',
                                  child: Text("മലയാളം (Malayalam - Default)", style: TextStyle(fontSize: 16)),
                                ),
                                DropdownMenuItem(
                                  value: 'en',
                                  child: Text("English", style: TextStyle(fontSize: 16)),
                                ),
                              ],
                              onChanged: (val) {
                                if (val != null) {
                                  setModalState(() => selectedLanguage = val);
                                }
                              },
                            ),
                          ),
                        ),
                        const SizedBox(height: 20),

                        // Address Field
                        _buildInputField(
                          controller: addressCtrl,
                          label: "മേൽവിലാസം (Address)",
                          hintText: "വീട്ടുപേര്, സ്ഥലം",
                          icon: Icons.home_outlined,
                          maxLines: 2,
                        ),
                        const SizedBox(height: 32),

                        // Save Button
                        SizedBox(
                          height: 56,
                          child: ElevatedButton.icon(
                            key: const Key('save_profile_button'),
                            style: ElevatedButton.styleFrom(
                              backgroundColor: const Color(0xFF00796B),
                              foregroundColor: Colors.white,
                              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                              elevation: 2,
                            ),
                            icon: const Icon(Icons.save_rounded, size: 24),
                            label: const Text(
                              "പ്രൊഫൈൽ മാറ്റങ്ങൾ സൂക്ഷിക്കുക (Save Changes)",
                              style: TextStyle(fontSize: 17, fontWeight: FontWeight.bold),
                            ),
                            onPressed: _isSaving
                                ? null
                                : () async {
                                    final trimmedName = nameCtrl.text.trim();
                                    if (trimmedName.isEmpty) {
                                      _showSnackBar("ദയവായി നിങ്ങളുടെ പേര് നൽകുക (Please enter your name)", Colors.redAccent);
                                      return;
                                    }

                                    Navigator.of(sheetCtx).pop();
                                    await _saveProfileChanges({
                                      'name': trimmedName,
                                      'gender': selectedGender,
                                      'date_of_birth': dobCtrl.text.trim().isNotEmpty ? dobCtrl.text.trim() : null,
                                      'age': int.tryParse(ageCtrl.text.trim()),
                                      'phone_number': phoneCtrl.text.trim().isNotEmpty ? phoneCtrl.text.trim() : null,
                                      'preferred_language': selectedLanguage,
                                      'address': addressCtrl.text.trim().isNotEmpty ? addressCtrl.text.trim() : null,
                                    });
                                  },
                          ),
                        ),
                        const SizedBox(height: 24),
                      ],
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

  // ---------------------------------------------------------------------------
  // EDIT CAREGIVER DETAILS MODAL
  // ---------------------------------------------------------------------------

  void _showEditCaregiverDialog() {
    final cgNameCtrl = TextEditingController(text: _profile['caregiver_name']?.toString() ?? '');
    final cgRelCtrl = TextEditingController(text: _profile['caregiver_relationship']?.toString() ?? '');
    final cgPhoneCtrl = TextEditingController(text: _profile['caregiver_phone']?.toString() ?? '');
    final cgEmailCtrl = TextEditingController(text: _profile['caregiver_email']?.toString() ?? '');

    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (sheetCtx) {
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
                width: 48,
                height: 5,
                decoration: BoxDecoration(
                  color: Colors.black26,
                  borderRadius: BorderRadius.circular(3),
                ),
              ),

              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 8),
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const Row(
                      children: [
                        Icon(Icons.shield_outlined, color: Color(0xFF00796B), size: 30),
                        SizedBox(width: 10),
                        Text(
                          "കെയർഗിവർ വിവരങ്ങൾ മാറ്റുക\n(Edit Caregiver Details)",
                          style: TextStyle(
                            fontSize: 19,
                            fontWeight: FontWeight.bold,
                            color: Color(0xFF315D54),
                          ),
                        ),
                      ],
                    ),
                    IconButton(
                      icon: const Icon(Icons.close, size: 28, color: Color(0xFF315D54)),
                      onPressed: () => Navigator.of(sheetCtx).pop(),
                    ),
                  ],
                ),
              ),
              const Divider(height: 1),

              Expanded(
                child: ListView(
                  padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 16),
                  children: [
                    // Explanatory security callout
                    Container(
                      padding: const EdgeInsets.all(14),
                      decoration: BoxDecoration(
                        color: const Color(0xFFE0F2F1),
                        borderRadius: BorderRadius.circular(14),
                        border: Border.all(color: const Color(0xFF80CBC4)),
                      ),
                      child: const Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Icon(Icons.info_outline, color: Color(0xFF00796B), size: 24),
                          SizedBox(width: 10),
                          Expanded(
                            child: Text(
                              "ഈ വിവരങ്ങൾ നിങ്ങളുടെ അടിയന്തര സാഹചര്യങ്ങൾക്കും പരിചരണത്തിനും വേണ്ടിയുള്ളതാണ്. ഇത് കെയർഗിവറുടെ ലോഗിൻ വിവരങ്ങളോ പാസ്‌വേഡോ മാറ്റില്ല.",
                              style: TextStyle(fontSize: 14, color: Color(0xFF004D40), height: 1.4),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 20),

                    // Caregiver Name
                    _buildInputField(
                      key: const Key('caregiver_name_input'),
                      controller: cgNameCtrl,
                      label: "കെയർഗിവറുടെ പേര് (Caregiver Name)",
                      hintText: "e.g. അഞ്ജലി, ഡോ. രവി",
                      icon: Icons.person_pin_outlined,
                    ),
                    const SizedBox(height: 20),

                    // Relationship
                    _buildInputField(
                      controller: cgRelCtrl,
                      label: "നിങ്ങളുമായുള്ള ബന്ധം (Relationship)",
                      hintText: "e.g. മകൾ, മകൻ, നഴ്സ്, സഹായി",
                      icon: Icons.people_outline,
                    ),
                    const SizedBox(height: 20),

                    // Phone Number
                    _buildInputField(
                      controller: cgPhoneCtrl,
                      label: "കെയർഗിവറുടെ ഫോൺ നമ്പർ (Phone)",
                      hintText: "e.g. 9876543210",
                      icon: Icons.phone_in_talk_outlined,
                      keyboardType: TextInputType.phone,
                    ),
                    const SizedBox(height: 20),

                    // Email Address
                    _buildInputField(
                      controller: cgEmailCtrl,
                      label: "ഇമെയിൽ വിലാസം (Email)",
                      hintText: "e.g. caregiver@example.com",
                      icon: Icons.email_outlined,
                      keyboardType: TextInputType.emailAddress,
                    ),
                    const SizedBox(height: 32),

                    // Save Button
                    SizedBox(
                      height: 56,
                      child: ElevatedButton.icon(
                        key: const Key('save_caregiver_button'),
                        style: ElevatedButton.styleFrom(
                          backgroundColor: const Color(0xFF00796B),
                          foregroundColor: Colors.white,
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                          elevation: 2,
                        ),
                        icon: const Icon(Icons.check_circle_outline, size: 24),
                        label: const Text(
                          "വിവരങ്ങൾ സൂക്ഷിക്കുക (Save Caregiver)",
                          style: TextStyle(fontSize: 17, fontWeight: FontWeight.bold),
                        ),
                        onPressed: _isSaving
                            ? null
                            : () async {
                                final email = cgEmailCtrl.text.trim();
                                if (email.isNotEmpty && !email.contains('@')) {
                                  _showSnackBar("ശരിയായ ഇമെയിൽ നൽകുക (Please enter valid email)", Colors.redAccent);
                                  return;
                                }

                                Navigator.of(sheetCtx).pop();
                                await _saveCaregiverChanges({
                                  'caregiver_name': cgNameCtrl.text.trim().isNotEmpty ? cgNameCtrl.text.trim() : null,
                                  'caregiver_relationship': cgRelCtrl.text.trim().isNotEmpty ? cgRelCtrl.text.trim() : null,
                                  'caregiver_phone': cgPhoneCtrl.text.trim().isNotEmpty ? cgPhoneCtrl.text.trim() : null,
                                  'caregiver_email': email.isNotEmpty ? email : null,
                                });
                              },
                      ),
                    ),
                    const SizedBox(height: 24),
                  ],
                ),
              ),
            ],
          ),
        );
      },
    );
  }

  // ---------------------------------------------------------------------------
  // SAVE ACTIONS
  // ---------------------------------------------------------------------------

  Future<void> _saveProfileChanges(Map<String, dynamic> updates) async {
    setState(() => _isSaving = true);

    try {
      final result = await LocalStorageService.updateProfileWithSync(
        baseUrl: widget.baseUrl,
        token: _token,
        elderId: _elderId,
        profileUpdates: updates,
        httpClient: widget.httpClient,
      );

      setState(() {
        _profile.addAll(updates);
        if (result['data'] is Map<String, dynamic>) {
          _profile.addAll(result['data'] as Map<String, dynamic>);
        }
      });

      final synced = result['synced'] == true;
      _showSnackBar(
        synced
            ? "പ്രൊഫൈൽ വിജയകരമായി അപ്‌ഡേറ്റ് ചെയ്തു (Profile updated successfully)"
            : "പ്രൊഫൈൽ ഫോണിൽ സൂക്ഷിച്ചു. ഇന്റർനെറ്റ് വരുമ്പോൾ സമന്വയിപ്പിക്കും (Saved offline)",
        synced ? const Color(0xFF00796B) : const Color(0xFFE65100),
      );

      widget.onProfileUpdated?.call();
    } catch (e) {
      _showSnackBar("പ്രൊഫൈൽ മാറ്റാൻ സാധിച്ചില്ല: $e", Colors.redAccent);
    } finally {
      if (mounted) {
        setState(() => _isSaving = false);
      }
    }
  }

  Future<void> _saveCaregiverChanges(Map<String, dynamic> updates) async {
    setState(() => _isSaving = true);

    try {
      final result = await LocalStorageService.updateCaregiverWithSync(
        baseUrl: widget.baseUrl,
        token: _token,
        elderId: _elderId,
        caregiverUpdates: updates,
        httpClient: widget.httpClient,
      );

      setState(() {
        _profile.addAll(updates);
        if (result['data'] is Map<String, dynamic>) {
          _profile.addAll(result['data'] as Map<String, dynamic>);
        }
      });

      final synced = result['synced'] == true;
      _showSnackBar(
        synced
            ? "കെയർഗിവർ വിവരങ്ങൾ അപ്‌ഡേറ്റ് ചെയ്തു (Caregiver updated successfully)"
            : "വിവരങ്ങൾ ഫോണിൽ സൂക്ഷിച്ചു (Saved offline)",
        synced ? const Color(0xFF00796B) : const Color(0xFFE65100),
      );

      widget.onProfileUpdated?.call();
    } catch (e) {
      _showSnackBar("വിവരങ്ങൾ മാറ്റാൻ സാധിച്ചില്ല: $e", Colors.redAccent);
    } finally {
      if (mounted) {
        setState(() => _isSaving = false);
      }
    }
  }

  void _showSnackBar(String message, Color bgColor) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        backgroundColor: bgColor,
        content: Text(
          message,
          style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold, color: Colors.white),
        ),
        duration: const Duration(seconds: 4),
      ),
    );
  }

  // ---------------------------------------------------------------------------
  // MAIN BUILD
  // ---------------------------------------------------------------------------

  @override
  Widget build(BuildContext context) {
    final name = _profile['name']?.toString() ?? widget.session['name'] ?? 'അപ്പൂപ്പൻ / അമ്മൂമ്മ';
    final gender = _profile['gender']?.toString();
    final dob = _profile['date_of_birth']?.toString();
    final age = _profile['age']?.toString();
    final phone = _profile['phone_number']?.toString();
    final lang = _profile['preferred_language']?.toString() == 'en' ? 'English' : 'മലയാളം (Malayalam)';
    final address = _profile['address']?.toString();
    final linkingCode = _profile['caregiver_linking_code']?.toString() ??
        widget.session['caregiver_linking_code'] ??
        '';

    final cgName = _profile['caregiver_name']?.toString();
    final cgRel = _profile['caregiver_relationship']?.toString();
    final cgPhone = _profile['caregiver_phone']?.toString();
    final cgEmail = _profile['caregiver_email']?.toString();

    final syncStatus = _profile['sync_status']?.toString() ?? 'synced';

    return Scaffold(
      backgroundColor: const Color(0xFFF4F8F6),
      appBar: AppBar(
        backgroundColor: const Color(0xFFF4F8F6),
        elevation: 0,
        leading: IconButton(
          icon: const Icon(Icons.arrow_back_ios_new, color: Color(0xFF315D54), size: 26),
          tooltip: "തിരികെ (Back)",
          onPressed: () => Navigator.of(context).pop(),
        ),
        title: const Text(
          "അക്കൗണ്ട് പ്രൊഫൈൽ (Account Profile)",
          style: TextStyle(
            color: Color(0xFF315D54),
            fontSize: 22,
            fontWeight: FontWeight.bold,
          ),
        ),
        actions: [
          // Sync badge
          Container(
            margin: const EdgeInsets.only(right: 16),
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
            decoration: BoxDecoration(
              color: syncStatus == 'pending'
                  ? const Color(0xFFFFECB3)
                  : const Color(0xFFE0F2F1),
              borderRadius: BorderRadius.circular(20),
              border: Border.all(
                color: syncStatus == 'pending'
                    ? const Color(0xFFFFB300)
                    : const Color(0xFF80CBC4),
              ),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(
                  syncStatus == 'pending' ? Icons.cloud_queue : Icons.cloud_done,
                  size: 16,
                  color: syncStatus == 'pending'
                      ? const Color(0xFFE65100)
                      : const Color(0xFF00796B),
                ),
                const SizedBox(width: 4),
                Text(
                  syncStatus == 'pending' ? 'ഓഫ്‌ലൈൻ' : 'സിങ്ക്ഡ്',
                  style: TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.bold,
                    color: syncStatus == 'pending'
                        ? const Color(0xFFE65100)
                        : const Color(0xFF00796B),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
      body: _isLoading
          ? const Center(child: CircularProgressIndicator(color: Color(0xFF00796B)))
          : Stack(
              children: [
                ListView(
                  padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 12),
                  children: [
                    // Senior Welcome Card
                    Container(
                      padding: const EdgeInsets.all(20),
                      decoration: BoxDecoration(
                        gradient: const LinearGradient(
                          colors: [Color(0xFF315D54), Color(0xFF1E3A3A)],
                          begin: Alignment.topLeft,
                          end: Alignment.bottomRight,
                        ),
                        borderRadius: BorderRadius.circular(24),
                        boxShadow: [
                          BoxShadow(
                            color: Colors.black.withValues(alpha: 0.1),
                            blurRadius: 12,
                            offset: const Offset(0, 4),
                          ),
                        ],
                      ),
                      child: Row(
                        children: [
                          CircleAvatar(
                            radius: 36,
                            backgroundColor: const Color(0xFF80CBC4),
                            child: const Icon(
                              Icons.person_rounded,
                              size: 46,
                              color: Color(0xFF0D1B1E),
                            ),
                          ),
                          const SizedBox(width: 16),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  name,
                                  style: const TextStyle(
                                    fontSize: 22,
                                    fontWeight: FontWeight.bold,
                                    color: Colors.white,
                                  ),
                                ),
                                const SizedBox(height: 4),
                                Text(
                                  _formatGender(gender),
                                  style: const TextStyle(
                                    fontSize: 15,
                                    color: Color(0xFFB2DFDB),
                                    fontWeight: FontWeight.w500,
                                  ),
                                ),
                                if (linkingCode.isNotEmpty) ...[
                                  const SizedBox(height: 6),
                                  Container(
                                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                                    decoration: BoxDecoration(
                                      color: Colors.white.withValues(alpha: 0.15),
                                      borderRadius: BorderRadius.circular(8),
                                    ),
                                    child: Text(
                                      "കെയർ കോഡ്: $linkingCode",
                                      style: const TextStyle(
                                        fontSize: 13,
                                        color: Colors.white,
                                        fontWeight: FontWeight.w600,
                                      ),
                                    ),
                                  ),
                                ],
                              ],
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 24),

                    // Section 1: Elder Details Card
                    _buildSectionHeader(
                      title: "വ്യക്തിഗത വിവരങ്ങൾ (Elder Details)",
                      actionLabel: "മാറ്റുക (Edit)",
                      icon: Icons.edit_outlined,
                      buttonKey: const Key('edit_profile_button'),
                      onAction: _showEditProfileDialog,
                    ),
                    const SizedBox(height: 10),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 12),
                      decoration: BoxDecoration(
                        color: Colors.white,
                        borderRadius: BorderRadius.circular(20),
                        boxShadow: [
                          BoxShadow(
                            color: Colors.black.withValues(alpha: 0.04),
                            blurRadius: 10,
                            offset: const Offset(0, 3),
                          ),
                        ],
                      ),
                      child: Column(
                        children: [
                          _buildDetailRow(
                            label: "പൂർണ്ണമായ പേര് (Full Name)",
                            value: name,
                            icon: Icons.person_outline,
                          ),
                          const Divider(height: 20),
                          _buildDetailRow(
                            label: "ലിംഗം (Gender)",
                            value: _formatGender(gender),
                            icon: Icons.wc_outlined,
                          ),
                          const Divider(height: 20),
                          _buildDetailRow(
                            label: "ജനനത്തീയതി / പ്രായം (DOB / Age)",
                            value: (dob != null && dob.isNotEmpty)
                                ? "$dob ${age != null ? '($age വയസ്സ്)' : ''}"
                                : (age != null ? "$age വയസ്സ്" : "നൽകിയിട്ടില്ല (Not set)"),
                            icon: Icons.cake_outlined,
                          ),
                          const Divider(height: 20),
                          _buildDetailRow(
                            label: "ഫോൺ നമ്പർ (Phone)",
                            value: phone ?? "നൽകിയിട്ടില്ല (Not set)",
                            icon: Icons.phone_outlined,
                          ),
                          const Divider(height: 20),
                          _buildDetailRow(
                            label: "ഭാഷ (Preferred Language)",
                            value: lang,
                            icon: Icons.language_outlined,
                          ),
                          const Divider(height: 20),
                          _buildDetailRow(
                            label: "മേൽവിലാസം (Address)",
                            value: address ?? "നൽകിയിട്ടില്ല (Not set)",
                            icon: Icons.location_on_outlined,
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 28),

                    // Section 2: Caregiver Details Card
                    _buildSectionHeader(
                      title: "കെയർഗിവറുടെ വിവരങ്ങൾ (Caregiver Details)",
                      actionLabel: "മാറ്റുക (Edit)",
                      icon: Icons.edit_outlined,
                      buttonKey: const Key('edit_caregiver_button'),
                      onAction: _showEditCaregiverDialog,
                    ),
                    const SizedBox(height: 10),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 12),
                      decoration: BoxDecoration(
                        color: Colors.white,
                        borderRadius: BorderRadius.circular(20),
                        boxShadow: [
                          BoxShadow(
                            color: Colors.black.withValues(alpha: 0.04),
                            blurRadius: 10,
                            offset: const Offset(0, 3),
                          ),
                        ],
                      ),
                      child: Column(
                        children: [
                          _buildDetailRow(
                            label: "കെയർഗിവറുടെ പേര് (Name)",
                            value: cgName ?? "ചേർത്തിട്ടില്ല (Not added)",
                            icon: Icons.supervisor_account_outlined,
                          ),
                          const Divider(height: 20),
                          _buildDetailRow(
                            label: "ബന്ധം (Relationship)",
                            value: cgRel ?? "നൽകിയിട്ടില്ല (Not set)",
                            icon: Icons.favorite_border,
                          ),
                          const Divider(height: 20),
                          _buildDetailRow(
                            label: "ഫോൺ നമ്പർ (Phone)",
                            value: cgPhone ?? "നൽകിയിട്ടില്ല (Not set)",
                            icon: Icons.phone_in_talk_outlined,
                          ),
                          const Divider(height: 20),
                          _buildDetailRow(
                            label: "ഇമെയിൽ വിലാസം (Email)",
                            value: cgEmail ?? "നൽകിയിട്ടില്ല (Not set)",
                            icon: Icons.email_outlined,
                          ),
                          const Divider(height: 20),
                          _buildDetailRow(
                            label: "ലിങ്കിംഗ് കോഡ് (Linking Code)",
                            value: linkingCode.isNotEmpty ? linkingCode : "ലഭ്യമല്ല",
                            icon: Icons.key_outlined,
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 32),
                  ],
                ),

                if (_isSaving)
                  Container(
                    color: Colors.black38,
                    child: const Center(
                      child: Card(
                        child: Padding(
                          padding: EdgeInsets.all(24),
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              CircularProgressIndicator(color: Color(0xFF00796B)),
                              SizedBox(height: 16),
                              Text("മാറ്റങ്ങൾ സൂക്ഷിക്കുന്നു...", style: TextStyle(fontSize: 16)),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
              ],
            ),
    );
  }

  // ---------------------------------------------------------------------------
  // HELPER WIDGETS
  // ---------------------------------------------------------------------------

  Widget _buildSectionHeader({
    required String title,
    required String actionLabel,
    required IconData icon,
    required VoidCallback onAction,
    Key? buttonKey,
  }) {
    return Row(
      mainAxisAlignment: MainAxisAlignment.spaceBetween,
      children: [
        Expanded(
          child: Text(
            title,
            style: const TextStyle(
              fontSize: 18,
              fontWeight: FontWeight.bold,
              color: Color(0xFF315D54),
            ),
          ),
        ),
        TextButton.icon(
          key: buttonKey,
          onPressed: onAction,
          icon: Icon(icon, size: 20, color: const Color(0xFF00796B)),
          label: Text(
            actionLabel,
            style: const TextStyle(
              color: Color(0xFF00796B),
              fontWeight: FontWeight.bold,
              fontSize: 15,
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildDetailRow({
    required String label,
    required String value,
    required IconData icon,
  }) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(icon, color: const Color(0xFF00796B), size: 24),
          const SizedBox(width: 14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  label,
                  style: const TextStyle(
                    fontSize: 14,
                    color: Color(0xFF71847E),
                    fontWeight: FontWeight.w600,
                  ),
                ),
                const SizedBox(height: 3),
                Text(
                  value,
                  style: const TextStyle(
                    fontSize: 17,
                    fontWeight: FontWeight.w600,
                    color: Color(0xFF263238),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildGenderOption({
    required String label,
    required String? value,
    required bool selected,
    required VoidCallback onTap,
  }) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(16),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
        decoration: BoxDecoration(
          color: selected ? const Color(0xFF00796B) : Colors.white,
          borderRadius: BorderRadius.circular(16),
          border: Border.all(
            color: selected ? const Color(0xFF00796B) : const Color(0xFFB2DFDB),
            width: 1.5,
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              selected ? Icons.check_circle : Icons.circle_outlined,
              size: 20,
              color: selected ? Colors.white : const Color(0xFF00796B),
            ),
            const SizedBox(width: 8),
            Flexible(
              child: Text(
                label,
                style: TextStyle(
                  fontSize: 15,
                  fontWeight: FontWeight.bold,
                  color: selected ? Colors.white : const Color(0xFF315D54),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildInputField({
    required TextEditingController controller,
    required String label,
    required String hintText,
    required IconData icon,
    TextInputType keyboardType = TextInputType.text,
    int maxLines = 1,
    Key? key,
  }) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          label,
          style: const TextStyle(
            fontSize: 16,
            fontWeight: FontWeight.bold,
            color: Color(0xFF315D54),
          ),
        ),
        const SizedBox(height: 6),
        TextField(
          key: key,
          controller: controller,
          keyboardType: keyboardType,
          maxLines: maxLines,
          style: const TextStyle(fontSize: 17, color: Color(0xFF263238)),
          decoration: InputDecoration(
            hintText: hintText,
            hintStyle: const TextStyle(fontSize: 15, color: Colors.black38),
            prefixIcon: Icon(icon, color: const Color(0xFF00796B)),
            filled: true,
            fillColor: Colors.white,
            contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(14),
              borderSide: const BorderSide(color: Color(0xFFB2DFDB)),
            ),
            enabledBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(14),
              borderSide: const BorderSide(color: Color(0xFFB2DFDB), width: 1.5),
            ),
            focusedBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(14),
              borderSide: const BorderSide(color: Color(0xFF00796B), width: 2),
            ),
          ),
        ),
      ],
    );
  }
}
