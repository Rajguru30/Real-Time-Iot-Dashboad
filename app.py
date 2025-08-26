import os, secrets, time
from datetime import datetime, timezone
from flask import Flask, request, jsonify, render_template, redirect, url_for
from flask_cors import CORS
from flask_socketio import SocketIO, join_room, emit
from bson import ObjectId
from mongo_config import get_db

# --- App setup ---
app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", secrets.token_hex(16))
CORS(app)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="eventlet")

db = get_db()
channels = db.channels            # { _id, name, description, fields[], is_public, read_key, write_key, created_at }
feeds = db.feeds                  # { _id, channel_id, data{field:value}, ts }
rules = db.rules                  # { _id, channel_id, field, op, threshold, message, created_at }

# --- Helpers ---
def oid(x): return ObjectId(x)
def now_iso(): return datetime.now(timezone.utc).isoformat()

def new_api_key():
    return secrets.token_urlsafe(16)

def sanitize_feed(doc):
    return {
        "entry_id": str(doc["_id"]),
        "created_at": doc["ts"],
        **doc["data"]
    }

# --- Web pages ---
@app.route("/")
def index():
    chs = list(channels.find({}, {"read_key": 1, "write_key": 1, "name": 1, "description": 1, "is_public": 1}))
    for c in chs:
        c["_id"] = str(c["_id"])
    return render_template("index.html", channels=chs)

@app.route("/channels/<cid>")
def channel_view(cid):
    ch = channels.find_one({"_id": oid(cid)})
    if not ch:
        return "Channel not found", 404
    ch["_id"] = str(ch["_id"])
    return render_template("channel.html", ch=ch)

# --- Channel management (minimal, no auth screen) ---
@app.route("/api/channels", methods=["POST"])
def create_channel():
    payload = request.get_json(force=True) or {}
    name = payload.get("name", "My Channel").strip()
    description = payload.get("description", "").strip()
    # fields: list of dicts: [{name:"temperature", unit:"°C"}, ...] up to 8
    fields = payload.get("fields", [])
    if not isinstance(fields, list) or len(fields) == 0:
        # default 4 fields
        fields = [
            {"name": "temperature", "unit": "°C"},
            {"name": "humidity", "unit": "%"},
            {"name": "voltage", "unit": "V"},
            {"name": "current", "unit": "A"},
        ]
    is_public = bool(payload.get("is_public", True))

    doc = {
        "name": name,
        "description": description,
        "fields": fields[:8],
        "is_public": is_public,
        "read_key": new_api_key(),
        "write_key": new_api_key(),
        "created_at": now_iso(),
    }
    res = channels.insert_one(doc)
    cid = str(res.inserted_id)
    doc["_id"] = cid
    return jsonify(doc), 201

@app.route("/api/channels", methods=["GET"])
def list_channels():
    chs = list(channels.find({}, {"name":1,"description":1,"is_public":1,"read_key":1}))
    for c in chs: c["_id"] = str(c["_id"])
    return jsonify(chs)

@app.route("/api/channels/<cid>", methods=["GET"])
def get_channel(cid):
    c = channels.find_one({"_id": oid(cid)})
    if not c: return jsonify({"error":"not found"}), 404
    c["_id"] = str(c["_id"])
    return jsonify(c)

# --- Ingest data (ThingSpeak-like) ---
# POST /api/channels/<cid>/update?api_key=WRITEKEY { "temperature": 30.5, "humidity": 44, ... }
@app.route("/api/channels/<cid>/update", methods=["POST"])
def post_update(cid):
    c = channels.find_one({"_id": oid(cid)})
    if not c: return jsonify({"error":"channel not found"}), 404

    api_key = request.args.get("api_key","")
    if api_key != c["write_key"]:
        return jsonify({"error":"invalid write api key"}), 401

    data = request.get_json(force=True) or {}
    # Only keep known fields
    allowed = {f["name"] for f in c.get("fields", [])}
    clean = {k: v for k, v in data.items() if k in allowed and isinstance(v, (int, float))}
    if not clean:
        return jsonify({"error":"no valid numeric fields in payload"}), 400

    doc = {"channel_id": c["_id"], "data": clean, "ts": now_iso()}
    res = feeds.insert_one(doc)
    entry = feeds.find_one({"_id": res.inserted_id})
    # realtime emit to channel room
    socketio.emit("new_data", {"channel_id": str(c["_id"]), **sanitize_feed(entry)}, to=f"channel:{cid}")

    # trigger checks
    check_triggers(c["_id"], clean)

    return jsonify({"success": True, "entry_id": str(res.inserted_id)})

# --- Read data (ThingSpeak-like) ---
# GET /api/channels/<cid>/feeds.json?api_key=READKEY&results=20
@app.route("/api/channels/<cid>/feeds.json", methods=["GET"])
def get_feeds_json(cid):
    c = channels.find_one({"_id": oid(cid)})
    if not c: return jsonify({"error":"channel not found"}), 404

    api_key = request.args.get("api_key","")
    # if private, require read key
    if not c.get("is_public", True) and api_key != c["read_key"]:
        return jsonify({"error":"invalid read api key"}), 401

    results = min(int(request.args.get("results", 20)), 200)
    docs = list(feeds.find({"channel_id": c["_id"]}).sort("_id", -1).limit(results))
    docs.reverse()
    return jsonify({
        "channel": {
            "id": str(c["_id"]),
            "name": c["name"],
            "description": c.get("description",""),
            "fields": c.get("fields", []),
            "updated_at": docs[-1]["ts"] if docs else c["created_at"],
        },
        "feeds": [sanitize_feed(d) for d in docs]
    })

# GET CSV export
@app.route("/api/channels/<cid>/feeds.csv", methods=["GET"])
def get_feeds_csv(cid):
    c = channels.find_one({"_id": oid(cid)})
    if not c: return "channel not found", 404

    api_key = request.args.get("api_key","")
    if not c.get("is_public", True) and api_key != c["read_key"]:
        return "invalid read api key", 401

    results = min(int(request.args.get("results", 100)), 1000)
    docs = list(feeds.find({"channel_id": c["_id"]}).sort("_id", -1).limit(results))
    docs.reverse()

    field_names = [f["name"] for f in c.get("fields", [])]
    rows = ["created_at," + ",".join(field_names)]
    for d in docs:
        row = [d["ts"]] + [str(d["data"].get(f,"")) for f in field_names]
        rows.append(",".join(row))
    csv_content = "\n".join(rows)
    return app.response_class(csv_content, mimetype="text/csv")

# --- Triggers (simple threshold) ---
# POST /api/channels/<cid>/rules?api_key=WRITEKEY
# body: {"field":"temperature","op":">","threshold":30,"message":"High temp!"}
@app.route("/api/channels/<cid>/rules", methods=["POST"])
def add_rule(cid):
    c = channels.find_one({"_id": oid(cid)})
    if not c: return jsonify({"error":"channel not found"}), 404
    api_key = request.args.get("api_key","")
    if api_key != c["write_key"]:
        return jsonify({"error":"invalid write api key"}), 401

    body = request.get_json(force=True) or {}
    field = body.get("field")
    op = body.get("op")
    threshold = body.get("threshold")
    message = body.get("message","Alert!")

    valid_ops = {">","<",">=","<=","==","!="}
    if field is None or op not in valid_ops or not isinstance(threshold,(int,float)):
        return jsonify({"error":"invalid rule"}), 400

    doc = {
        "channel_id": c["_id"], "field": field, "op": op,
        "threshold": float(threshold), "message": message,
        "created_at": now_iso()
    }
    rules.insert_one(doc)
    return jsonify({"success": True})

def compare(op, a, b):
    return {
        ">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b, "==": a == b, "!=": a != b
    }[op]

def check_triggers(channel_id, data_dict):
    for r in rules.find({"channel_id": channel_id}):
        f = r["field"]
        if f in data_dict:
            try:
                if compare(r["op"], float(data_dict[f]), float(r["threshold"])):
                    # emit alert to channel room
                    socketio.emit("alert", {
                        "channel_id": str(channel_id),
                        "field": f, "op": r["op"],
                        "threshold": r["threshold"],
                        "value": data_dict[f],
                        "message": r.get("message","Alert!"),
                        "ts": now_iso()
                    }, to=f"channel:{str(channel_id)}")
            except Exception:
                pass

# --- Socket.IO rooms (per channel) ---
@socketio.on("join_channel")
def on_join(data):
    cid = data.get("channel_id")
    if not cid: return
    room = f"channel:{cid}"
    join_room(room)
    emit("info", {"message": f"Joined {room}"})

# --- Seed one channel (optional helper) ---
@app.route("/seed", methods=["POST"])
def seed():
    """Quickly create a channel and return keys."""
    doc = {
        "name": "Demo Channel",
        "description": "ESP32 demo sensors",
        "fields": [
            {"name":"temperature","unit":"°C"},
            {"name":"humidity","unit":"%"},
            {"name":"voltage","unit":"V"},
            {"name":"current","unit":"A"}
        ],
        "is_public": True,
        "read_key": new_api_key(),
        "write_key": new_api_key(),
        "created_at": now_iso()
    }
    res = channels.insert_one(doc)
    doc["_id"] = str(res.inserted_id)
    return jsonify(doc)

if __name__ == "__main__":
    # Run with eventlet for Socket.IO long-poll/WebSocket support
    socketio.run(app, host="0.0.0.0", port=5000, debug=True)
