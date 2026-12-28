"""All tunable rules live here so they can be read (and defended) in one place."""

# ----------------------------------------------------------------------------
# Input layout. Only these columns are ever read; any other column in a file is
# ignored (allow-list: an unexpected column can never leak into the output).
# ----------------------------------------------------------------------------
SCHEMA = {
    "patients": {
        "required": ["Id", "BIRTHDATE"],
        "optional": ["DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "PREFIX", "FIRST",
                     "LAST", "SUFFIX", "MAIDEN", "BIRTHPLACE", "ADDRESS", "ZIP",
                     "GENDER", "RACE", "ETHNICITY"],
    },
    "conditions": {
        "required": ["PATIENT", "START", "CODE", "DESCRIPTION"],
        "optional": ["STOP", "ENCOUNTER"],
    },
    "medications": {
        "required": ["PATIENT", "START", "CODE", "DESCRIPTION"],
        "optional": ["STOP", "ENCOUNTER", "REASONCODE", "REASONDESCRIPTION"],
    },
    "observations": {
        "required": ["PATIENT", "DATE", "CODE", "VALUE"],
        "optional": ["ENCOUNTER", "DESCRIPTION", "UNITS", "TYPE"],
    },
}

EARLIEST_DATE = "1900-01-01"          # anything earlier is treated as a data error

# ----------------------------------------------------------------------------
# Lab unit handling
# ----------------------------------------------------------------------------
# One canonical unit per lab code. Normally the most common unit in the data is
# chosen; codes listed here are pinned so researchers always get the same unit.
PINNED_UNITS = {"4548-4": "%"}        # HbA1c, NGSP %

# Spelling variants of the same unit (matched case-insensitively).
UNIT_ALIASES = {
    "[iu]/l": "U/L",
    "u/l": "U/L",
}

# (code or "*", from_unit, to_unit) -> (factor, offset); value_new = value*factor + offset
UNIT_CONVERSIONS = {
    ("*", "g/dL", "g/L"): (10.0, 0.0),
    ("*", "g/L", "g/dL"): (0.1, 0.0),
    # HbA1c IFCC (mmol/mol) -> NGSP (%): NGSP = 0.09148 * IFCC + 2.152
    ("4548-4", "mmol/mol", "%"): (0.09148, 2.152),
    # eGFR: the same LOINC code is reported as "mL/min/{1.73_m2}" (17k rows) and as
    # bare "mL/min" (15k rows) whose description reads "Glomerular filtration rate/1.73 sq M".
    # ASSUMPTION (documented in DESIGN.md): the bare label just dropped the normalisation.
    ("33914-3", "mL/min", "mL/min/{1.73_m2}"): (1.0, 0.0),
}

# Gross-error ranges, in the canonical unit. Outside -> rejected. These are deliberately
# WIDE: they catch wrong units and decimal slips (HbA1c "53 %"), they do not second-guess
# unusual-but-possible values.
PLAUSIBLE_RANGES = {
    "4548-4": (2.0, 25.0),     # HbA1c %
    "8302-2": (20.0, 260.0),   # body height, cm
    "29463-7": (0.2, 700.0),   # body weight, kg
    "8480-6": (40.0, 300.0),   # systolic BP, mmHg
    "8462-4": (20.0, 200.0),   # diastolic BP, mmHg
}

# ----------------------------------------------------------------------------
# Privacy
# ----------------------------------------------------------------------------
MIN_K = 10                  # no count below this is ever released
SHIFT_MIN_DAYS = 30         # per-patient date shift magnitude, either direction
SHIFT_MAX_DAYS = 730
MAX_ANSWERED_QUERIES = 1000  # query budget per store

# ----------------------------------------------------------------------------
# Drug name normalisation
# ----------------------------------------------------------------------------
NOISE_WORDS = {
    "hydrochloride", "hydrocholoride", "hydrobromide", "sodium", "potassium",
    "sulfate", "sulphate", "acetate", "succinate", "maleate", "tartrate",
    "mesylate", "citrate", "phosphate", "besylate", "fumarate", "bromide",
    "calcium", "hydrate", "monohydrate", "dihydrate", "bitartrate", "dihydrochloride",
    "porcine", "modified", "propionate",
}

# "ferrous sulfate", "calcium carbonate": here the first word is the cation and the name IS the salt.
CATION_FIRST = {"ferrous", "ferric", "calcium", "magnesium", "zinc", "potassium", "sodium", "lithium"}
