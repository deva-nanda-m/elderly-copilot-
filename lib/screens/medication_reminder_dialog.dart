import 'package:flutter/material.dart';
import '../services/medication_reminder_service.dart';

/// Senior-Friendly, High-Contrast Accessible Medication Reminder Dialog/Sheet
/// Provides:
/// - Clear typography and high contrast for seniors
/// - Prominent display of single or multiple simultaneous medications with exact dosage & instructions
/// - 3 large accessible buttons: Taken (കഴിച്ചു), Remind Later (പിന്നീട്), Not Taken (കഴിച്ചില്ല)
/// - Replay speech audio button
class MedicationReminderModal extends StatelessWidget {
  final MedicationReminderItem reminder;
  final VoidCallback onReplaySpeech;
  final Function(String response) onResponseSelected;
  final bool isSpeaking;

  const MedicationReminderModal({
    super.key,
    required this.reminder,
    required this.onReplaySpeech,
    required this.onResponseSelected,
    this.isSpeaking = false,
  });

  static Future<void> show({
    required BuildContext context,
    required MedicationReminderItem reminder,
    required VoidCallback onReplaySpeech,
    required Function(String response) onResponseSelected,
    bool isSpeaking = false,
  }) {
    return showModalBottomSheet(
      context: context,
      isDismissible: false,
      enableDrag: false,
      isScrollControlled: true,
      useSafeArea: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) => MedicationReminderModal(
        reminder: reminder,
        onReplaySpeech: onReplaySpeech,
        onResponseSelected: (response) {
          Navigator.of(ctx).pop();
          onResponseSelected(response);
        },
        isSpeaking: isSpeaking,
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final mediaQuery = MediaQuery.of(context);
    final maxHeight = mediaQuery.size.height * 0.90;
    final isMultiMed = reminder.medicines.length > 1;

    return Center(
      child: ConstrainedBox(
        constraints: BoxConstraints(
          maxWidth: 600,
          maxHeight: maxHeight,
        ),
        child: Container(
          decoration: const BoxDecoration(
            color: Color(0xFFF9FBFB),
            borderRadius: BorderRadius.vertical(top: Radius.circular(32)),
            boxShadow: [
              BoxShadow(
                color: Colors.black26,
                blurRadius: 24,
                offset: Offset(0, -6),
              ),
            ],
          ),
          child: SafeArea(
            top: false,
            child: SingleChildScrollView(
              padding: const EdgeInsets.fromLTRB(22, 18, 22, 28),
              physics: const BouncingScrollPhysics(),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  // Header Drag Handle
                  Center(
                    child: Container(
                      width: 48,
                      height: 5,
                      decoration: BoxDecoration(
                        color: Colors.black26,
                        borderRadius: BorderRadius.circular(3),
                      ),
                    ),
                  ),
                  const SizedBox(height: 16),

                  // Header: Pill Icon + Title
                  Row(
                    children: [
                      Container(
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: const Color(0xFFE0F2F1),
                          borderRadius: BorderRadius.circular(16),
                          border: Border.all(color: const Color(0xFF80CBC4)),
                        ),
                        child: const Icon(
                          Icons.medication_rounded,
                          color: Color(0xFF00796B),
                          size: 32,
                        ),
                      ),
                      const SizedBox(width: 14),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              isMultiMed
                                  ? "മരുന്നുകളുടെ സമയം! (Medicines Time)"
                                  : "മരുന്ന് സമയം! (Medicine Time)",
                              style: const TextStyle(
                                fontSize: 20,
                                fontWeight: FontWeight.bold,
                                color: Color(0xFF1E3833),
                              ),
                            ),
                            const SizedBox(height: 2),
                            Text(
                              "സമയക്രമം: ${reminder.scheduledTime}",
                              style: const TextStyle(
                                fontSize: 14,
                                fontWeight: FontWeight.w600,
                                color: Color(0xFF5A756E),
                              ),
                            ),
                          ],
                        ),
                      ),
                      // Replay Audio button
                      IconButton.filledTonal(
                        icon: Icon(
                          isSpeaking ? Icons.volume_up : Icons.replay,
                          color: const Color(0xFF00796B),
                        ),
                        tooltip: "ശബ്ദം വീണ്ടും കേൾക്കുക",
                        onPressed: onReplaySpeech,
                      ),
                    ],
                  ),
                  const SizedBox(height: 16),

                  // Medicine Cards (Single or Multiple)
                  if (!isMultiMed)
                    _buildMedicineCard(
                      name: reminder.medicineName,
                      dosage: reminder.dosage,
                      instructions: reminder.instructions,
                    )
                  else
                    Column(
                      children: reminder.medicines.map((m) {
                        return Padding(
                          padding: const EdgeInsets.only(bottom: 10),
                          child: _buildMedicineCard(
                            name: m['medicine_name']?.toString() ?? 'മരുന്ന്',
                            dosage: m['dosage']?.toString() ?? '',
                            instructions: m['instructions']?.toString(),
                          ),
                        );
                      }).toList(),
                    ),

                  const SizedBox(height: 20),

                  // Question Prompt
                  Center(
                    child: Text(
                      isMultiMed
                          ? "നിങ്ങൾ ഈ മരുന്നുകൾ കഴിച്ചോ?"
                          : "നിങ്ങൾ ഈ മരുന്ന് കഴിച്ചോ?",
                      style: const TextStyle(
                        fontSize: 19,
                        fontWeight: FontWeight.bold,
                        color: Color(0xFF263238),
                      ),
                    ),
                  ),
                  const SizedBox(height: 16),

                  // -------------------------------------------------------------------
                  // ACCESSIBLE ACTION BUTTONS (TAKEN, REMIND LATER, NOT TAKEN)
                  // -------------------------------------------------------------------

                  // 1. TAKEN (കഴിച്ചു) - Prominent Emerald Green Button
                  ElevatedButton(
                    key: const ValueKey('btn_med_taken'),
                    onPressed: () => onResponseSelected('taken'),
                    style: ElevatedButton.styleFrom(
                      backgroundColor: const Color(0xFF2E7D32),
                      foregroundColor: Colors.white,
                      padding: const EdgeInsets.symmetric(vertical: 16),
                      elevation: 4,
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(18),
                      ),
                    ),
                    child: const Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        Icon(Icons.check_circle_rounded, size: 28),
                        SizedBox(width: 10),
                        Flexible(
                          child: Text(
                            "കഴിച്ചു (Taken)",
                            style: TextStyle(
                              fontSize: 19,
                              fontWeight: FontWeight.bold,
                              letterSpacing: 0.3,
                            ),
                            overflow: TextOverflow.ellipsis,
                          ),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: 12),

                  // 2. REMIND LATER (പിന്നീട് ഓർമ്മിപ്പിക്കുക) - Warm Orange Button
                  ElevatedButton(
                    key: const ValueKey('btn_med_snooze'),
                    onPressed: () => onResponseSelected('snoozed'),
                    style: ElevatedButton.styleFrom(
                      backgroundColor: const Color(0xFFEF6C00),
                      foregroundColor: Colors.white,
                      padding: const EdgeInsets.symmetric(vertical: 14),
                      elevation: 2,
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(18),
                      ),
                    ),
                    child: const Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        Icon(Icons.access_time_filled_rounded, size: 24),
                        SizedBox(width: 8),
                        Flexible(
                          child: Text(
                            "പിന്നീട് ഓർമ്മിപ്പിക്കുക (Remind Later)",
                            style: TextStyle(
                              fontSize: 16,
                              fontWeight: FontWeight.bold,
                            ),
                            overflow: TextOverflow.ellipsis,
                          ),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: 12),

                  // 3. NOT TAKEN (കഴിച്ചില്ല) - Soft Gray/Red Outline Button
                  OutlinedButton(
                    key: const ValueKey('btn_med_skipped'),
                    onPressed: () => onResponseSelected('skipped'),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: const Color(0xFFC62828),
                      side: const BorderSide(color: Color(0xFFE57373), width: 1.5),
                      padding: const EdgeInsets.symmetric(vertical: 14),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(18),
                      ),
                    ),
                    child: const Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        Icon(Icons.cancel_outlined, size: 24),
                        SizedBox(width: 8),
                        Flexible(
                          child: Text(
                            "കഴിച്ചില്ല (Not Taken)",
                            style: TextStyle(
                              fontSize: 16,
                              fontWeight: FontWeight.bold,
                            ),
                            overflow: TextOverflow.ellipsis,
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildMedicineCard({
    required String name,
    required String dosage,
    String? instructions,
  }) {
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(20),
        border: Border.all(color: const Color(0xFFB2DFDB), width: 1.5),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.04),
            blurRadius: 10,
            offset: const Offset(0, 3),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            name,
            style: const TextStyle(
              fontSize: 22,
              fontWeight: FontWeight.bold,
              color: Color(0xFF004D40),
              letterSpacing: 0.2,
            ),
          ),
          const SizedBox(height: 6),
          Row(
            children: [
              const Icon(Icons.fitness_center, size: 18, color: Color(0xFF00796B)),
              const SizedBox(width: 6),
              Text(
                "അളവ്: $dosage",
                style: const TextStyle(
                  fontSize: 16,
                  fontWeight: FontWeight.w600,
                  color: Color(0xFF263238),
                ),
              ),
            ],
          ),
          if (instructions != null && instructions.trim().isNotEmpty) ...[
            const SizedBox(height: 8),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
              decoration: BoxDecoration(
                color: const Color(0xFFFFF9C4),
                borderRadius: BorderRadius.circular(10),
                border: Border.all(color: const Color(0xFFFFF176)),
              ),
              child: Row(
                children: [
                  const Icon(Icons.info_outline, size: 18, color: Color(0xFFF57F17)),
                  const SizedBox(width: 6),
                  Expanded(
                    child: Text(
                      instructions,
                      style: const TextStyle(
                        fontSize: 13,
                        fontWeight: FontWeight.w600,
                        color: Color(0xFFE65100),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ],
      ),
    );
  }
}
