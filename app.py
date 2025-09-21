# app.py
import os
import sqlite3
import json
import hashlib
import uuid
import datetime
from flask import Flask, render_template, request, redirect, url_for, send_from_directory, jsonify

import qrcode

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(APP_DIR, "ledger.db")
QRCODE_DIR = os.path.join(APP_DIR, "static", "qrcodes")
os.makedirs(QRCODE_DIR, exist_ok=True)

app = Flask(__name__, static_folder="static", template_folder="templates")

# ---------- Database helpers ----------
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id TEXT,
            batch_id TEXT,
            supplier TEXT,
            origin TEXT,
            mfg_date TEXT,
            created_at TEXT,
            token TEXT UNIQUE,
            record_hash TEXT
        )
    ''')
    conn.commit()
    conn.close()

def compute_hash(record: dict) -> str:
    # deterministic JSON: sorted keys, compact separators
    s = json.dumps(record, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(s.encode('utf-8')).hexdigest()

def insert_batch(product_id, batch_id, supplier, origin, mfg_date):
    token = str(uuid.uuid4())  # verification token used in QR and URL
    created_at = datetime.datetime.utcnow().isoformat() + "Z"
    record = {
        "product_id": product_id,
        "batch_id": batch_id,
        "supplier": supplier,
        "origin": origin,
        "mfg_date": mfg_date,
        "created_at": created_at,
        "token": token
    }
    record_hash = compute_hash(record)

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''
        INSERT INTO batches (product_id, batch_id, supplier, origin, mfg_date, created_at, token, record_hash)
        VALUES (?,?,?,?,?,?,?,?)
    ''', (product_id, batch_id, supplier, origin, mfg_date, created_at, token, record_hash))
    conn.commit()
    new_id = c.lastrowid
    conn.close()

    # generate QR (point to verification URL)
    verify_url = f"{request_host()}/verify/{token}"
    img = qrcode.make(verify_url)
    qr_path = os.path.join(QRCODE_DIR, f"{token}.png")
    img.save(qr_path)

    return {"id": new_id, "token": token, "verify_url": verify_url, "qr_path": qr_path, "record_hash": record_hash}

def get_batch_by_token(token):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('SELECT id, product_id, batch_id, supplier, origin, mfg_date, created_at, token, record_hash FROM batches WHERE token=?', (token,))
    row = c.fetchone()
    conn.close()
    if not row:
        return None
    keys = ["id","product_id","batch_id","supplier","origin","mfg_date","created_at","token","record_hash"]
    return dict(zip(keys, row))

def request_host():
    # safe helper to build base URL
    # if request context available, use request.host_url
    from flask import request as _req
    try:
        return _req.host_url.rstrip('/')
    except RuntimeError:
        return "http://127.0.0.1:5000"

# ---------- Routes ----------

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("register.html")
    # POST form submission
    product_id = request.form.get("product_id", "").strip()
    batch_id = request.form.get("batch_id", "").strip()
    supplier = request.form.get("supplier", "").strip()
    origin = request.form.get("origin", "").strip()
    mfg_date = request.form.get("mfg_date", "").strip()
    if not (product_id and batch_id and supplier):
        return render_template("register.html", error="Product ID, Batch ID and Supplier are required.", form=request.form)
    result = insert_batch(product_id, batch_id, supplier, origin, mfg_date)
    return render_template("registered.html", result=result)

@app.route("/verify/<token>", methods=["GET"])
def verify(token):
    batch = get_batch_by_token(token)
    if not batch:
        return render_template("verify.html", found=False, token=token)
    # Recompute hash on-the-fly from stored record fields (simulate verification)
    record = {
        "product_id": batch["product_id"],
        "batch_id": batch["batch_id"],
        "supplier": batch["supplier"],
        "origin": batch["origin"],
        "mfg_date": batch["mfg_date"],
        "created_at": batch["created_at"],
        "token": batch["token"]
    }
    recomputed_hash = compute_hash(record)
    verified = recomputed_hash == batch["record_hash"]
    return render_template("verify.html", found=True, batch=batch, verified=verified, recomputed_hash=recomputed_hash)

@app.route("/qrcode/<token>")
def qrcode_image(token):
    path = os.path.join(QRCODE_DIR, f"{token}.png")
    if not os.path.exists(path):
        return "QR code not found", 404
    return send_from_directory(os.path.join("static","qrcodes"), f"{token}.png")

@app.route("/verify_by_token", methods=["GET","POST"])
def verify_by_token():
    if request.method == "GET":
        return render_template("verify_by_token.html")
    token = request.form.get("token","").strip()
    if not token:
        return render_template("verify_by_token.html", error="Please enter a token or scan a QR code.")
    return redirect(url_for("verify", token=token))

@app.route("/admin/list")
def admin_list():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('SELECT id, product_id, batch_id, supplier, origin, mfg_date, created_at, token FROM batches ORDER BY id DESC')
    rows = c.fetchall()
    conn.close()
    keys = ["id","product_id","batch_id","supplier","origin","mfg_date","created_at","token"]
    batches = [dict(zip(keys,row)) for row in rows]
    return render_template("admin_list.html", batches=batches)

# API endpoint for automated registration (optional)
@app.route("/api/register", methods=["POST"])
def api_register():
    data = request.json
    required = ["product_id","batch_id","metadata"]
    if not data or any(k not in data for k in required):
        return jsonify({"error":"product_id, batch_id and metadata required"}), 400
    metadata = data["metadata"]
    supplier = metadata.get("supplier","")
    origin = metadata.get("origin","")
    mfg_date = metadata.get("mfg_date","")
    # insert (we need request context for URL building so call with test_request_context if needed)
    res = insert_batch(data["product_id"], data["batch_id"], supplier, origin, mfg_date)
    # return verification URL
    return jsonify({"verify_url": res["verify_url"], "token": res["token"]})

# ---------- Initialize ----------
if __name__ == "__main__":
    init_db()
    # Optionally create a sample record if DB empty (helps demo quickly)
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('SELECT COUNT(*) FROM batches')
    count = c.fetchone()[0]
    conn.close()
    if count == 0:
        # create sample batch once at startup (only if empty)
        with app.test_request_context('/'):
            insert_batch("SAMPLE-PROD-001", "SAMPLE-BATCH-001", "DemoSupplier", "India", "2025-09-21")
        print("Sample batch created for demo.")
    print("Starting app on http://127.0.0.1:5000")
    app.run(debug=True)
