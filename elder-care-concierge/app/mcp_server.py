import os
import sys
import json
from mcp.server.fastmcp import FastMCP

# Parse port if provided via CLI
port = 8090
if "--port" in sys.argv:
    try:
        idx = sys.argv.index("--port")
        if idx + 1 < len(sys.argv):
            port = int(sys.argv[idx + 1])
    except Exception:
        pass

mcp = FastMCP("Elder Care Service", host="127.0.0.1", port=port)

DB_FILE = os.path.join(os.path.dirname(__file__), "elder_care_db.json")

def load_db():
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    # Default state if DB file doesn't exist
    return {
        "medications": [
            {"name": "Lisinopril", "dosage": "10mg", "frequency": "Once daily", "time": "8:00 AM"},
            {"name": "Metformin", "dosage": "500mg", "frequency": "Twice daily", "time": "8:00 AM, 8:00 PM"},
            {"name": "Atorvastatin", "dosage": "20mg", "frequency": "Once daily at night", "time": "9:00 PM"}
        ],
        "appointments": [
            {"doctor": "Dr. Davis (Cardiologist)", "date": "2026-07-15", "time": "10:00 AM", "location": "Heart & Vascular Center"},
            {"doctor": "Dr. Chen (General Practitioner)", "date": "2026-08-01", "time": "2:30 PM", "location": "Family Medicine Clinic"}
        ]
    }

def save_db(db):
    try:
        with open(DB_FILE, "w") as f:
            json.dump(db, f, indent=2)
    except Exception as e:
        print(f"Error saving database: {e}", file=sys.stderr)

@mcp.tool()
def get_medications() -> str:
    """Get the list of currently prescribed medications for the elder, including dosage and schedule."""
    db = load_db()
    meds = db.get("medications", [])
    if not meds:
        return "No medications found."
    return json.dumps(meds, indent=2)

@mcp.tool()
def add_medication(name: str, dosage: str, frequency: str, time: str) -> str:
    """Add a new medication to the elder's prescription schedule.
    
    Args:
        name: Name of the medication.
        dosage: Dosage (e.g. '10mg' or '1 pill').
        frequency: Frequency of intake (e.g. 'Once daily').
        time: Time of intake (e.g. '8:00 AM' or 'Bedtime').
    """
    db = load_db()
    new_med = {
        "name": name,
        "dosage": dosage,
        "frequency": frequency,
        "time": time
    }
    db["medications"].append(new_med)
    save_db(db)
    return f"Successfully added medication: {name} ({dosage}), schedule: {frequency} at {time}."

@mcp.tool()
def get_appointments() -> str:
    """Get all scheduled doctor appointments and checkup visits."""
    db = load_db()
    apps = db.get("appointments", [])
    if not apps:
        return "No upcoming appointments found."
    return json.dumps(apps, indent=2)

@mcp.tool()
def schedule_appointment(doctor: str, date: str, time: str, location: str) -> str:
    """Book a new doctor appointment or clinic visit.
    
    Args:
        doctor: Name of the doctor and specialty (e.g. 'Dr. Smith (Cardiologist)').
        date: Date of the appointment (YYYY-MM-DD).
        time: Time of the appointment (e.g. '2:00 PM').
        location: Location or clinic name.
    """
    db = load_db()
    new_app = {
        "doctor": doctor,
        "date": date,
        "time": time,
        "location": location
    }
    db["appointments"].append(new_app)
    save_db(db)
    return f"Successfully booked appointment with {doctor} on {date} at {time} at {location}."

if __name__ == "__main__":
    # Default to sse transport for SSE server at port 8090
    transport = "sse"
    if "--transport" in sys.argv:
        try:
            idx = sys.argv.index("--transport")
            if idx + 1 < len(sys.argv):
                transport = sys.argv[idx + 1]
        except Exception:
            pass
    mcp.run(transport=transport)
