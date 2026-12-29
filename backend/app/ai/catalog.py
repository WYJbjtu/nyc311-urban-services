"""Reviewed public first-level vocabulary for the pinned edition, never request text."""

from backend.app.db import edition
from backend.app.schemas.geography import BOROUGHS

# Reviewed HPD-only code pairs in the research edition. Mixed-agency labels
# such as Plumbing and Elevator remain separate even when the spelling matches.
HPD_CONCEPTS = frozenset(
    (
        "appliance|door/window|electric|flooring/stairs|general|heat/hot water|"
        "outside building|paint/plaster|safety|unsanitary condition|water leak"
    ).split("|")
)

EDITION = "9767c5876521e37918c8ccc4ec73224f"
AGENCIES = "DCWP DEP DHS DOB DOE DOHMH DOT DPR DSNY EDC HPD NYPD OOS OTI TLC".split()
CATEGORIES = """AHV Inspection Unit
APPLIANCE
ASBESTOS
Abandoned Bike
Abandoned Vehicle
Air Quality
Animal Facility - No Permit
Animal in a Park
Animal-Abuse
Asbestos
BEST/Site Safety
Beach/Pool/Sauna Complaint
Bench
Bike Rack
Bike/Roller/Skate Chronic
Blocked Driveway
Boilers
Borough Office
Bridge Condition
Broken Parking Meter
Building Condition
Building Drinking Water Tank
Building/Use
Bus Stop Shelter Complaint
Bus Stop Shelter Placement
Calorie Labeling
Cannabis Retailer
Commercial Disposal Complaint
Construction Lead Dust
Construction Safety Enforcement
Consumer Complaint
Cooling Tower
Cranes and Derricks
Curb Condition
DEP Highway Condition
DEP Sidewalk Condition
DEP Street Condition
DOOR/WINDOW
DSNY Internal
Damaged Tree
Day Care
Dead Animal
Dead/Dying Tree
Dept of Investigations
Derelict Vehicles
Dirty Condition
Disorderly Youth
Drinking
Drinking Water
Drug Activity
Dry Weather Discharge
Dumpster Complaint
E-Scooter
ELECTRIC
ELEVATOR
Electrical
Elevator
Emergency Response Team (ERT)
Encampment
FHV Licensee Complaint
FLOORING/STAIRS
Ferry Complaint
Ferry Inquiry
Food Establishment
Food Poisoning
For Hire Vehicle Complaint
For Hire Vehicle Report
Found Property
GENERAL
General Construction/Plumbing
Graffiti
Green Infrastructure
Green Taxi Complaint
Green Taxi Report
HEAT/HOT WATER
Harboring Bees/Wasps
Hazardous Materials
Highway Condition
Highway Sign - Damaged
Highway Sign - Dangling
Highway Sign - Missing
Homeless Person Assistance
Illegal Animal Kept as Pet
Illegal Animal Sold
Illegal Dumping
Illegal Fireworks
Illegal Parking
Illegal Posting
Illegal Tree Damage
Incorrect Data
Indoor Air Quality
Indoor Sewage
Industrial Waste
Institution Disposal Complaint
Investigations and Discipline (IAD)
Lead
Leaning Bar
Lifeguard
LinkNYC
Litter Basket Complaint
Litter Basket Request
Lost Property
Lot Condition
Maintenance or Facility
Missed Collection
Mobile Food Vendor
Mold
Mosquitoes
Municipal Parking Facility
New Tree Request
Noise
Noise - Commercial
Noise - Helicopter
Noise - House of Worship
Noise - Park
Noise - Residential
Noise - Street/Sidewalk
Noise - Vehicle
Non-Emergency Police Matter
Non-Residential Heat
OUTSIDE BUILDING
Obstruction
Oil or Gas Spill
Outdoor Dining
Overgrown Tree/Branches
PAINT/PLASTER
PLUMBING
Panhandling
Pet Sale
Pet Shop
Plant
Plumbing
Poison Ivy
Posting Advertisement
Public Payphone Complaint
Public Toilet
Radioactive Material
Real Time Enforcement
Recycling Basket Complaint
Residential Disposal Complaint
Rodent
Root/Sewer/Sidewalk Condition
SAFETY
SNW
Sanitation Worker or Vehicle Complaint
Scaffold Safety
School Maintenance
Sewer
Sewer Maintenance
Sidewalk Condition
Smoking or Vaping
Snow or Ice
Special Natural Area District (SNAD)
Special Projects Inspection Team (SPIT)
Squeegee
Standing Water
Street Condition
Street Light Condition
Street Sign - Damaged
Street Sign - Dangling
Street Sign - Missing
Street Sweeping Complaint
Tanning
Tattooing
Taxi Complaint
Taxi Compliment
Taxi Licensee Complaint
Taxi Report
Tobacco or Non-Tobacco Sale
Traffic
Traffic Signal Condition
Transfer Station Complaint
Tunnel Condition
UNSANITARY CONDITION
Unleashed Dog
Unsanitary Animal Facility
Unsanitary Animal Pvt Property
Unsanitary Pigeon Condition
Unspecified
Uprooted Stump
Urinating in Public
Vendor Enforcement
Violation of Park Rules
WATER LEAK
Waste Water Treatment Plant
Water Conservation
Water Maintenance
Water Quality
Water System
Wayfinding
Window Guard
Wood Pile Remaining
X-Ray Machine/Equipment""".splitlines()

# Exact labels in the refreshed official dictionary; variants remain distinct in the facts.
REVIEWED_ADDITIONS = {
    "Door/Window",
    "Bike/Roller/Skate",
    "Outside Building",
    "Building Marshal's Office",
    "Water Leak",
    "Special Operations",
    "Hazardous Material",
    "Retailer Complaint",
    "Building Marshals office",
    "Citi Bike",
    "Safety",
    "Electric",
    "General",
    "Unsanitary Condition",
    "Heat/Hot Water",
    "Paint/Plaster",
    "Flooring/Stairs",
    "Trapping Pigeon",
    "Appliance",
    "Unspecified (category)",
}
REVIEWED_CATEGORIES = set(CATEGORIES) | REVIEWED_ADDITIONS
REVIEWED_AGENCIES = set(AGENCIES) | {"NYC311-PRD", "Unspecified (agency)"}
ACADEMIC_COUNT = 3_022_059
RESEARCH = edition.accepted()[1] if edition.research() else None
if RESEARCH:
    EDITION = RESEARCH["edition"]
    AGENCIES = RESEARCH["agencies"]
    CATEGORIES = RESEARCH["categories"]
COUNT = RESEARCH["count"] if RESEARCH else ACADEMIC_COUNT

# Public semantic contract, not a list of executable SQL expressions. Related
# labels are possible definitions, not automatic synonyms or exhaustive sets.
METADATA = {
    "dataset": "nyc311",
    "dimensions": {
        "place": "NYC > borough > reported district (regular boards only, not boundaries)",
        "calendar": "created wall time: day, week (Mon), month, quarter; weekday = pooled Mon-Sun",
        "classification": "category (exclusive first level), agency (code)",
    },
    "metrics": {
        "count": "all requests created in cohort, any status",
        "share": "100 * count / base within prefix before ranking",
        "daily": "count / selected calendar days in time bucket, not per capita",
        "closed_percent": "100 * currently Closed / count",
        "hours": "median recorded hours among eligible Closed; p25 and p75 are quartiles",
        "contribution": "100 * count delta / prefix net change, may exceed 100 or be negative",
    },
    "related_labels": {
        "noise": [c for c in CATEGORIES if c == "Noise" or c.startswith("Noise - ")],
        "heat": [
            c for c in CATEGORIES if c.casefold() in {"heat/hot water", "non-residential heat"}
        ],
        "parking": ["Illegal Parking", "Broken Parking Meter", "Municipal Parking Facility"],
        "possible parking overlap, not explicitly parking": ["Blocked Driveway"],
    },
    "limits": "Reporting matters; no population, quality, causal, live or annual inference.",
    "source": "NYC 311, creation dates, one category per request; NOT incidents or live data",
    "complete": (
        [RESEARCH["first"], RESEARCH["last_complete_month_end"]]
        if RESEARCH
        else ["2025-01-01", "2025-10-31"]
    ),
    "partial": (
        f"Observed through {RESEARCH['last']} inclusive; latest day provisional. "
        "No later observations; Dec 2024 pilot is archived separately."
        if RESEARCH
        else "December 2024 pilot only; no other coverage"
    ),
    "boroughs": BOROUGHS,
    "agencies": AGENCIES,
    "categories": CATEGORIES,
}
