import re
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "database" / "ddi.db"


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


ALIASES = {
    "tylenol": "paracetamol",
    "acetaminophen": "paracetamol",
    "ibuprofen tablet": "ibuprofen",
    "warfarin tablet": "warfarin",
}


def normalize_medicine_name(name):
    """
    Basic normalization for medicine names.
    Removes common strength expressions for simple matching.
    """
    name = name.lower().strip()
    name = re.sub(r"\s+", " ", name)
    name = re.sub(r"\b\d+(\.\d+)?\s*(mg|mcg|g|ml)\b", "", name)
    name = re.sub(r"\s+", " ", name).strip()
    return ALIASES.get(name, name)


def find_interaction(drug1, drug2):
    a = normalize_medicine_name(drug1)
    b = normalize_medicine_name(drug2)

    conn = get_connection()
    row = conn.execute("""
        SELECT *
        FROM drug_interactions
        WHERE
            (LOWER(drug_a) = ? AND LOWER(drug_b) = ?)
            OR
            (LOWER(drug_a) = ? AND LOWER(drug_b) = ?)
        LIMIT 1
    """, (a, b, b, a)).fetchone()
    conn.close()
    return row


def check_interactions(new_medicine, existing_medicines):
    results = []
    for medicine in existing_medicines:
        interaction = find_interaction(new_medicine, medicine)
        if interaction:
            results.append(dict(interaction))

    severity_order = {
        "High": 0,
        "Moderate": 1,
        "Low": 2
    }

    results.sort(
        key=lambda item: severity_order.get(item["severity"], 99)
    )

    return results
