import os
import time
from datetime import datetime

import pandas as pd
import requests
from flask import Flask, render_template, request, jsonify, session
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix

from database import engine

app = Flask(__name__)
# Chạy sau nginx tại /camera_offline/: tin các header X-Forwarded-* (For, Proto, Host, Prefix)
# để url_for() sinh đúng /camera_offline/static/... và /camera_offline/api/...
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "WVN_PORTAL_2026")

# Trang được nhúng trong iframe của dashboard:
#  - Cùng domain (khuyên dùng, reverse proxy): để mặc định (Lax)
#  - Khác domain / site: SESSION_SAMESITE=None và SESSION_SECURE=1 (bắt buộc https)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE=os.environ.get("SESSION_SAMESITE", "Lax"),
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_SECURE", "0") == "1",
)

# Đăng nhập dùng chung LDAP với server Node (server.js -> POST /api/login)
NODE_LOGIN_URL = os.environ.get("NODE_LOGIN_URL", "http://localhost:3000/api/login")
SESSION_TTL_SEC = 30 * 60

TABLE = "itsec_camera_offline_record"
STATUSES = ["Not Start", "Ongoing", "Close"]


def current_user():
    """Trả về username nếu phiên đăng nhập còn hạn (30 phút, gia hạn khi còn dùng)."""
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
    # status: 'Not Start' | 'Ongoing' | 'Close' | 'all' (3 trạng thái) | không truyền (hiện toàn bộ như trước)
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
    order by
	case
		process_status
        when 'Not Start' then 3
		when 'Ongoing' then 2
		when 'Close' then 1
		else 0
	end desc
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
        logged_in=bool(current_user()),
    )


# ---------------------------------------------------------------------------
# Đăng nhập: chuyển tiếp sang server Node (LDAP) -> giống đăng nhập ở dashboard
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
        session.clear()
        session["user"] = username
        session["login_at"] = time.time()
        return jsonify({"success": True})

    code = r.status_code if r.status_code in (400, 401, 403) else 401
    return jsonify({"success": False, "message": body.get("message", "Login failed")}), code


@app.route('/api/logout', methods=['POST'])
def api_logout():
    session.clear()
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# Sửa bản ghi: bắt buộc đã đăng nhập, ghi tên người xử lý vào process_user
# ---------------------------------------------------------------------------
@app.route('/edit_camera_offline', methods=['POST'])
def edit_camera_offline():
    user = current_user()
    if not user:
        return jsonify({"success": False, "message": "Login required", "code": "LOGIN_REQUIRED"}), 401

    if not data.get("process_reason") or not str(data.get("process_reason")).strip():
        return jsonify({
            "success": False,
            "message": "Process Reason is required."
        })
    if (
        data.get("process_reason") == "其它(请在Remark备注)"
        and
        (
            not data.get("process_remark")
            or not str(data.get("process_remark")).strip()
        )
    ):

        return jsonify({
            "success": False,
            "message": "Process Remark is required."
        })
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
                    """), 
                    {
                        "process_status": data.get("process_status"),
                        "process_date": datetime.now(),
                        "process_reason": data.get("process_reason"),
                        "process_remark": data.get("process_remark"),
                        "nvr_ip": data.get("nvr_ip"),
                        "nvr_cameraid": data.get("nvr_cameraid"),
                        "name": data.get("name"),
                        "ipaddress": data.get("ipaddress")
                    })

    if result.rowcount == 0:
        return jsonify({"success": False, "message": "Record not found."})

    return jsonify({"success": True})


if __name__ == "__main__":
    # Chỉ để chạy thử: production dùng gunicorn (xem hướng dẫn). Cổng 5000 đã bị app monitorcamera dùng.
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5002)), debug=True)
