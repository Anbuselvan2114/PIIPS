"""India Post PIN code structure, used to tell whether a PIN can belong to a
state. Nothing here ever changes a PIN or an invoice's status: a PIN is
always saved exactly as the PDF prints it, and one that does not fit is only
shown as a warning, so a person checks it.

A PIN has 6 digits and never starts with 0. Its first digit is the postal
region, its first two digits the postal circle (one state or a few
neighbouring ones). Neighbouring states share circles (UP/Uttarakhand,
Andhra Pradesh/Telangana, Bihar/Jharkhand), so each state lists every
prefix it can have.
"""

import re

# GST state code -> PIN prefixes (2 digits, or 3 where a circle is shared by
# a small territory).
_STATE_PIN_PREFIXES = {
    "01": ("18", "19"),                      # Jammu and Kashmir
    "02": ("17",),                           # Himachal Pradesh
    "03": ("14", "15", "16"),                # Punjab
    "04": ("16",),                           # Chandigarh
    "05": ("24", "25", "26"),                # Uttarakhand
    "06": ("12", "13"),                      # Haryana
    "07": ("11",),                           # Delhi
    "08": ("30", "31", "32", "33", "34"),    # Rajasthan
    "09": ("20", "21", "22", "23", "24", "25", "26", "27", "28"),  # Uttar Pradesh
    "10": ("80", "81", "82", "83", "84", "85"),  # Bihar
    "11": ("737",),                          # Sikkim
    "12": ("79",),                           # Arunachal Pradesh
    "13": ("79",),                           # Nagaland
    "14": ("79",),                           # Manipur
    "15": ("79",),                           # Mizoram
    "16": ("79",),                           # Tripura
    "17": ("79",),                           # Meghalaya
    "18": ("78",),                           # Assam
    "19": ("70", "71", "72", "73", "74"),    # West Bengal
    "20": ("80", "81", "82", "83", "84", "85"),  # Jharkhand
    "21": ("75", "76", "77"),                # Odisha
    "22": ("49",),                           # Chhattisgarh
    "23": ("45", "46", "47", "48"),          # Madhya Pradesh
    "24": ("36", "37", "38", "39"),          # Gujarat
    "25": ("396",),                          # Daman and Diu
    "26": ("396",),                          # Dadra and Nagar Haveli and Daman and Diu
    "27": ("40", "41", "42", "43", "44"),    # Maharashtra
    "28": ("50", "51", "52", "53"),          # Andhra Pradesh (before 2014)
    "29": ("56", "57", "58", "59"),          # Karnataka
    "30": ("403",),                          # Goa
    "31": ("682",),                          # Lakshadweep
    "32": ("67", "68", "69"),                # Kerala
    "33": ("60", "61", "62", "63", "64", "65", "66"),  # Tamil Nadu
    "34": ("605", "607", "609", "533", "673"),  # Puducherry
    "35": ("744",),                          # Andaman and Nicobar Islands
    "36": ("50",),                           # Telangana
    "37": ("50", "51", "52", "53"),          # Andhra Pradesh
    "38": ("194",),                          # Ladakh
}


def well_formed(pin):
    """Six digits, not starting with 0.
    Sample: well_formed('600017') -> True; well_formed('060017') -> False"""
    return bool(re.fullmatch(r"[1-9]\d{5}", str(pin or "").strip()))


def fits_state(pin, state_code):
    """True when `pin` can belong to the state with this GST state code; None
    when the state code is unknown (nothing to check against).
    Sample: fits_state('600017', '33') -> True; fits_state('560001', '33') -> False"""
    prefixes = _STATE_PIN_PREFIXES.get(str(state_code or "").strip()[:2])
    if prefixes is None:
        return None
    pin = str(pin or "").strip()
    return well_formed(pin) and pin.startswith(prefixes)


def problem(pin, gstin):
    """Why `pin` cannot be right for the party with this GSTIN, or "" when it
    fits (or there is nothing to compare: no PIN, or no GSTIN).
    Sample: problem('560001', '33AABCP8005C2ZZ') -> 'PIN 560001 is not in state 33'"""
    pin = str(pin or "").strip()
    if not pin:
        return ""
    if not well_formed(pin):
        return f"PIN {pin} is not a valid 6-digit PIN"
    gstin = str(gstin or "").strip()
    if not re.match(r"\d{2}", gstin):
        return ""
    if fits_state(pin, gstin[:2]) is False:
        return f"PIN {pin} is not in state {gstin[:2]}"
    return ""


_STATE_NAMES = None


def _state_name(code):
    global _STATE_NAMES
    if _STATE_NAMES is None:
        from backend.reading.invoice_schema import STATE_CODES
        _STATE_NAMES = {k: v[0] for k, v in STATE_CODES.items()}
    return _STATE_NAMES.get(code, code)


def warnings(header):
    """Warnings for the PIN codes saved on one Purchase Header (its column
    values). Vendor and Pay-to PINs are checked against the vendor's GST
    state too; the ship-to PIN only for its shape, since goods are often
    delivered to another state.
    Sample: warnings({"Buy-from Post Code": "60017", "Vendor GST Reg. No.": "33..."})
            -> ["Vendor PIN code 60017 is not a 6-digit PIN - it might be wrong, please check."]"""
    gstin = str(header.get("Vendor GST Reg. No.") or "").strip()
    state = gstin[:2] if re.fullmatch(r"\d{2}", gstin[:2]) else ""
    seen, out = set(), []
    for label, col, check_state in (("Vendor", "Buy-from Post Code", True),
                                    ("Pay-to", "Pay-to Post Code", True),
                                    ("Ship-to", "Ship-to Post Code", False)):
        pin = str(header.get(col) or "").strip()
        if not pin or (pin, check_state) in seen:
            continue
        seen.add((pin, check_state))
        if not well_formed(pin):
            out.append(f"{label} PIN code {pin} is not a 6-digit PIN - it might be wrong, please check.")
        elif check_state and state and fits_state(pin, state) is False:
            out.append(f"{label} PIN code {pin} is not in the vendor's GST state "
                       f"({_state_name(state)}) - it might be wrong, please check.")
    return out
