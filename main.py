from flask import Flask, render_template
from database import engine
import pandas as pd
from sqlalchemy import text
from flask import request, jsonify,session,redirect
from datetime import datetime
from flask import request, jsonify
from werkzeug.utils import secure_filename
from flask import send_file
from io import BytesIO

app = Flask(__name__)
app.secret_key = "WVN_PORTAL_2026"

@app.route('/')
def camera_offline():
    sql = """
    SELECT
        nvr_ip,	
        nvr_cameraid,
        name,	
        ipaddress,	
        status,	
        offlineminute,
        offlinetime,
        onlinetime,	
        trandate,	
        updatedate,
        remark,	
        excludecamera,	
        excludecreatedate,	
        excludeupdatedate,
        insertdate,
        process_status,	
        process_date,
        process_user,	
        process_reason,	
        process_remark
    FROM itsec_camera_offline_record
    ORDER BY insertdate DESC
    """
    
    df = pd.read_sql(sql, engine)
    df = df.astype(object).where(pd.notnull(df), '')
    columns = list(df.columns)
    db_columns = list(df.columns)
    rows = df.values.tolist()
    data = df.fillna("").to_dict('records')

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
        query_params={}
)

@app.route('/edit_camera_offline', methods=['POST'])
def edit_camera_offline():

    data = request.get_json()
    if not data.get("process_reason") or not str(data.get("process_reason")).strip():
        return jsonify({
            "success": False,
            "message": "Process Reason is required."
        })
    if not data.get("process_remark") or not str(data.get("process_remark")).strip():
        return jsonify({
            "success": False,
            "message": "Process Remark is required."
        })
    with engine.begin() as conn:

        conn.execute(text("""
            UPDATE itsec_camera_offline_record
            SET
                process_status = :process_status,
                process_date = :process_date,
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

    return jsonify({
        "success": True
    })
          
if __name__ == "__main__":
    app.run(debug=True)