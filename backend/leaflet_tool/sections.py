"""The Leaflet tab's columns, in the sheet's order, and what belongs in each."""

# (sheet column, key, what the AI should put there)
SECTIONS = [
    ("Uses", "uses", "What the medicine is used for."),
    ("Dosing", "dosage", "Recommended doses: amount, how often, maximum per day, by age or weight group."),
    ("How to Take", "how_to_take", "How to take or use it: with water, with or without food, swallow whole, shake, etc."),
    ("Missed Dose", "missed_dose", "What to do if a dose is missed."),
    ("Overdose", "overdose", "What to do if too much is taken, and overdose signs."),
    ("Do Not Use If", "do_not_use_if", "Who must not take it (contraindications, allergies)."),
    ("Warnings", "warnings", "Warnings and precautions: talk to your doctor before taking it if..."),
    ("Pregnancy and Breastfeeding", "pregnancy", "Pregnancy, breastfeeding and fertility."),
    ("Food, Drinks and Alcohol", "food_alcohol", "Taking it with food, drinks or alcohol."),
    ("Driving", "driving", "Driving and using machines."),
    ("Interactions", "interactions", "Other medicines or substances it interacts with."),
    ("Side Effects", "side_effects", "Side effects, with how common they are if the leaflet says."),
    ("Serious Side Effects", "serious_side_effects",
     "Side effects that need urgent help or stopping the medicine (stop taking and see a doctor if...)."),
    ("Storage", "storage", "How to store it, shelf life, and disposal."),
]

KEYS = [key for _, key, _ in SECTIONS]
TITLES = {key: title for title, key, _ in SECTIONS}

# Exact header row of the Leaflet tab in "Pharmacy World Product Sheets"
LEAFLET_HEADERS = (
    ["Leaflet ID"] + [t for t, _, _ in SECTIONS] + ["Leaflet Date"] + [f"{t} (AR)" for t, _, _ in SECTIONS]
    + ["Insert photo reference (optional)", "Checked By", "Checked At"]
)

NA = "N/A"
