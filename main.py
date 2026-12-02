import os
import time
from datetime import datetime

import pandas as pd
import requests
from flask import Flask, render_template, request, jsonify, session
from itsdangerous import URLSafeTimedSerializer, BadSignature
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix

from database import engine

app = Flask(__name__)
# Chay sau nginx tai /camera_offline/: tin cac header X-Forwarded-* (For, Proto, Host, Prefix)
# de url_for() sinh dung /camera_offline/static/... va /camera_offline/api/...
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "WVN_PORTAL_2026")

# Trang duoc nhung trong iframe cua dashboard:
#  - Cung domain (khuyen dung, reverse proxy): de mac dinh (Lax)
#  - Khac domain / site: SESSION_SAMESITE=None va SESSION_SECURE=1 (bat buoc https)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE=os.environ.get("SESSION_SAMESITE", "Lax"),
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_SECURE", "0") == "1",
)

# Dang nhap dung chung LDAP voi server Node (server.js -> POST /api/login)
NODE_LOGIN_URL = os.environ.get("NODE_LOGIN_URL", "http://localhost:3000/api/login")
SESSION_TTL_SEC = 30 * 60

TABLE = "itsec_camera_offline_record"
STATUSES = ["Not Start", "Ongoing", "Close"]
# Reason "Other (please explain in Remark)": Process Remark is required only for this reason
REASON_OTHER = "\u5176\u5b83(\u8bf7\u5728Remark\u5907\u6ce8)"


# Token ky so (khong phu thuoc cookie): tra ve khi dang nhap, trinh duyet gui lai qua header X-Auth-Token.
# Dung duoc ca khi cookie session bi chan / bi trung ten / bi mat khi nhung trong iframe.
auth_serializer = URLSafeTimedSerializer(app.secret_key, salt="camera-offline-auth")


def user_from_request():
    """Nguoi dung hop le: uu tien token trong header, neu khong co thi dung cookie session."""
    token = request.headers.get("X-Auth-Token", "").strip()
    if token:
        try:
            data = auth_serializer.loads(token, max_age=SESSION_TTL_SEC)
            if data.get("user"):
                return data["user"]
        except BadSignature:
            pass
    return current_user()


def current_user():
    """Tra ve username neu phien dang nhap con han (30 phut, gia han khi con dung)."""
    user = session.get("user")
    login_at = session.get("login_at", 0)
    if not user or time.time() - login_at > SESSION_TTL_SEC:
        session.clear()
        return None
    session["login_at"] = time.time()
    return user


def status_counts():
    sql = text(f"""
        SELECT process_status, COUNT(*) AS total
        FROM {TABLE}
        WHERE process_status IN ('Not Start', 'Ongoing', 'Close')
        GROUP BY process_status
    """)
    out = {s: 0 for s in STATUSES}
    with engine.connect() as conn:
        for row in conn.execute(sql):
            if row[0] in out:
                out[row[0]] = int(row[1])
    return out


@app.route('/')
def camera_offline():
    # status: 'Not Start' | 'Ongoing' | 'Close' | 'all' (3 trang thai) | khong truyen (hien toan bo nhu truoc)
    status = request.args.get('status', '').strip()
    embed = request.args.get('embed') == '1'

    where, params = "", {}
    if status in STATUSES:
        where, params = "WHERE process_status = :status", {"status": status}
    elif status == 'all':
        where = "WHERE process_status IN ('Not Start', 'Ongoing', 'Close')"
    else:
        status = ''

    sql = f"""
    SELECT
            nvr_ip,
            nvr_cameraid,
            name,
            ipaddress,
            status,
            offlinetime exceptiontime,
            onlinetime normaltime,
            process_status,
            process_reason,
            process_remark,
            process_date,
            process_user,
            trandate,
            excludecamera,
            excludecreatedate,
            excludeupdatedate,
            insertdate
    FROM {TABLE}
    {where}
    ORDER BY
        CASE process_status
            WHEN 'Not Start' THEN 3
            WHEN 'Ongoing' THEN 2
            WHEN 'Close' THEN 1
            ELSE 0
        END DESC
    """

    with engine.connect() as conn:
        df = pd.read_sql(text(sql), conn, params=params)
    df = df.astype(object).where(pd.notnull(df), '')
    columns = list(df.columns)
    db_columns = list(df.columns)
    rows = df.values.tolist()

    counts = status_counts()

    return render_template(
        "camera_offline_record.html",
        table_title="Camera Offline Record",
        columns=columns,
        db_columns=db_columns,
        rows=rows,
        total_records=len(rows),
        page=1,
        page_size=len(rows),
        total_pages=1,
        query_params={},
        embed=embed,
        status=status,
        statuses=STATUSES,
        counts=counts,
        counts_total=sum(counts.values()),
        user=current_user(),
        logged_in=bool(current_user()),
    )


# ---------------------------------------------------------------------------
# Dang nhap: chuyen tiep sang server Node (LDAP) -> giong dang nhap o dashboard
# ---------------------------------------------------------------------------
@app.route('/api/login', methods=['POST'])
def api_login():
    data = request.get_json(silent=True) or {}
    username = str(data.get('username') or '').strip()
    password = str(data.get('password') or '')

    if not username or not password:
        return jsonify({"success": False, "message": "Missing username or password"}), 400

    try:
        r = requests.post(
            NODE_LOGIN_URL,
            json={"username": username, "password": password},
            timeout=15,
        )
        body = r.json()
    except Exception as e:
        return jsonify({"success": False, "message": f"Cannot reach login service: {e}"}), 502

    if r.ok and body.get("success"):
        # Ma nhan vien: uu tien empid do server Node tra ve (dung theo DB), khong co thi dung username da nhap
        empid = str(((body.get("user") or {}).get("empid")) or username).strip()
        session.clear()
        session["user"] = empid
        session["login_at"] = time.time()
        token = auth_serializer.dumps({"user": empid})
        return jsonify({"success": True, "username": empid, "token": token})

    code = r.status_code if r.status_code in (400, 401, 403) else 401
    return jsonify({"success": False, "message": body.get("message", "Login failed")}), code


@app.route('/api/logout', methods=['POST'])
def api_logout():
    session.clear()
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# Sua ban ghi: bat buoc da dang nhap, ghi ten nguoi xu ly vao process_user
# ---------------------------------------------------------------------------
@app.route('/edit_camera_offline', methods=['POST'])
def edit_camera_offline():
    user = user_from_request()
    if not user:
        app.logger.warning(
            "edit_camera_offline 401: has_token=%s has_cookie_session=%s",
            bool(request.headers.get("X-Auth-Token")), "session" in request.cookies)
        return jsonify({"success": False, "message": "Login required", "code": "LOGIN_REQUIRED"}), 401

    data = request.get_json(silent=True) or {}

    if data.get("process_status") not in STATUSES:
        return jsonify({"success": False, "message": "Invalid Process Status."})

    reason = str(data.get("process_reason") or "").strip()
    remark = str(data.get("process_remark") or "").strip()

    if not reason:
        return jsonify({"success": False, "message": "Process Reason is required."})
    if reason == REASON_OTHER and not remark:
        return jsonify({"success": False, "message": "Process Remark is required."})

    with engine.begin() as conn:
        result = conn.execute(text(f"""
            UPDATE {TABLE}
            SET
                process_status = :process_status,
                process_date = :process_date,
                process_user = :process_user,
                process_reason = :process_reason,
                process_remark = :process_remark
            WHERE
                nvr_ip = :nvr_ip
                AND nvr_cameraid = :nvr_cameraid
                AND name = :name
                AND ipaddress = :ipaddress
        """), {
            "process_status": data.get("process_status"),
            "process_date": datetime.now(),
            "process_user": user,   # employee id of the logged-in user (from the signed token / session, not from the client)
            "process_reason": reason,
            "process_remark": remark or None,
            "nvr_ip": data.get("nvr_ip"),
            "nvr_cameraid": data.get("nvr_cameraid"),
            "name": data.get("name"),
            "ipaddress": data.get("ipaddress"),
        })

    if result.rowcount == 0:
        return jsonify({"success": False, "message": "Record not found."})

    return jsonify({"success": True})


if __name__ == "__main__":
    # Chi de chay thu: production dung gunicorn (xem huong dan). Cong 5000 da bi app monitorcamera dung.
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5002)), debug=True)