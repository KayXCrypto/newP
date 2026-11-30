
import os
import re
import sys
import shutil
import queue
import threading
import tkinter as tk

from tkinter import ttk, messagebox
from datetime import datetime
from pathlib import Path

import psycopg2
from psycopg2 import sql
from openpyxl import load_workbook


# ============================================================
# 1. CONFIGURATION
# ============================================================

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent

EXCEL_FILE = BASE_DIR / "IT_Inventory.xlsx"
LOG_DIR = BASE_DIR / "logs"

DB_CONFIG = {
    "host": "10.69.20.168",
    "port": 5440,
    "database": "WVNISMSP",
    "user": "isms",
    "password": os.getenv("ISMS_DB_PASSWORD", "WVN!ismsprd2501"),
    "connect_timeout": 10,
}

# Main inventory table
MAIN_SCHEMA = "isms"
MAIN_TABLE = "computerinfooffline"

# DIMM / HDD device table
DEVICE_SCHEMA = "isms"
DEVICE_TABLE = "isms_autocheckdevicebase_offline"

# Excel sheet
WORKSHEET_NAME = "ComputerInfo"

# Main inventory columns in PostgreSQL
DB_COLUMNS = [
    "computername",
    "ipaddress",
    "osuserid",
    "trndate",
    "updatedate",
    "domainname",
    "osversion",
    "ostype",
    "cpu",
    "memory",
    "availablememory",
    "hdddrivesname",
    "hddsize",
    "processcount",
    "osinstalltime",
    "osstarttime",
    "mbinfo",
    "powerstatus",
    "batterystatus",
    "ofcntrtscan",
    "ofctmlisten",
    "ofcversion",
    "usbfile",
    "computersn",
    "osversionnum",
    "totalcpu",
    "appversion",
    "ismsstatus",
    "ismsversion",
    "insertdate",
    "sitename",
    "wirelessname",
]

TIMESTAMP_COLUMNS = {
    "trndate",
    "updatedate",
    "insertdate",
    "osinstalltime",
    "osstarttime",
}


# ============================================================
# 2. GENERAL FUNCTIONS
# ============================================================

def parse_datetime(value):
    """Convert Excel date/string to Python datetime."""
    if value is None or value == "":
        return None

    if isinstance(value, datetime):
        return value

    text_value = str(value).strip()

    formats = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y/%m/%d %H:%M:%S",
        "%Y-%m-%d",
        "%d/%m/%Y %H:%M:%S",
    ]

    for fmt in formats:
        try:
            return datetime.strptime(text_value, fmt)
        except ValueError:
            continue

    return None


def parse_number(value):
    if value is None:
        return 0.0

    if isinstance(value, (int, float)):
        return float(value)

    match = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))

    if not match:
        return 0.0

    return float(match.group(0))


def calculate_hdd_total(hdd_size):
    if hdd_size is None or str(hdd_size).strip() == "":
        return "0.00"

    if isinstance(hdd_size, (int, float)):
        return f"{float(hdd_size):.2f}"

    values = re.findall(
        r"\d+(?:\.\d+)?",
        str(hdd_size).replace(",", "")
    )

    total = sum(float(value) for value in values)

    return f"{total:.2f}"


def get_value(row_data, column_name, default=None):
    """Get a value from a dictionary without case sensitivity."""
    if column_name in row_data:
        return row_data[column_name]

    lower_name = column_name.lower()

    for key, value in row_data.items():
        if str(key).strip().lower() == lower_name:
            return value

    return default


def get_excel_data_as_dict(ws, row_number, header_map):
    """Read one Excel row and convert it to a dictionary."""
    result = {}

    for column_name, column_index in header_map.items():
        result[column_name] = ws.cell(
            row=row_number,
            column=column_index
        ).value

    return result


def get_header_map(ws):
    """Read Excel headers and return {header: column_index}."""
    header_map = {}

    for col in range(1, ws.max_column + 1):
        value = ws.cell(row=1, column=col).value

        if value is not None:
            header_map[str(value).strip().lower()] = col

    return header_map


def set_excel_value(ws, row_number, header_map, column_name, value):
    """Write a value to an Excel cell using its header."""
    column_index = header_map.get(column_name.lower())

    if column_index is None:
        raise ValueError(
            f"Excel is missing required column: {column_name}"
        )

    ws.cell(row=row_number, column=column_index).value = value


# ============================================================
# 3. DATABASE CONNECTION
# ============================================================

def get_db_connection():
    if not DB_CONFIG["password"]:
        raise RuntimeError(
            "Database password is missing. "
            "Please set the ISMS_DB_PASSWORD environment variable."
        )

    return psycopg2.connect(**DB_CONFIG)


def check_database_connection():
    conn = None

    try:
        conn = get_db_connection()

        with conn.cursor() as cursor:
            cursor.execute("SELECT 1")

        return True, "PostgreSQL connection successful"

    except Exception as error:
        return False, str(error)

    finally:
        if conn:
            conn.close()


# ============================================================
# 4. INSERT MAIN INVENTORY DATA
# ============================================================

def insert_data(cursor, row_data):
    """
    Insert one computer record into:
    isms.computerinfooffline
    """

    values = []

    for column in DB_COLUMNS:
        value = get_value(row_data, column)

        if column in TIMESTAMP_COLUMNS:
            value = parse_datetime(value)

        if isinstance(value, str):
            value = value.strip()

            if value == "":
                value = None

        values.append(value)

    query = sql.SQL(
        "INSERT INTO {}.{} ({}) VALUES ({})"
    ).format(
        sql.Identifier(MAIN_SCHEMA),
        sql.Identifier(MAIN_TABLE),
        sql.SQL(", ").join(
            sql.Identifier(column) for column in DB_COLUMNS
        ),
        sql.SQL(", ").join(
            sql.Placeholder() for _ in DB_COLUMNS
        )
    )

    cursor.execute(query, values)


# ============================================================
# 5. INSERT DIMM / HDD DEVICE DATA
# ============================================================

def insert_device_data(cursor, row_data):
    """
    Insert two device records for each computer:
      1. DIMM_TOTAL
      2. HDD_TOTAL

    Target:
      isms.isms_autocheckdevicebase_offline
    """

    computername = get_value(row_data, "computername")
    computersn = get_value(row_data, "computersn")

    # DIMM_TOTAL: total physical memory
    memory_value = get_value(row_data, "memory")
    dimm_total = f"{parse_number(memory_value):.2f}"

    # HDD_TOTAL: sum of HDD sizes
    hdd_size = get_value(row_data, "hddsize")
    hdd_total = calculate_hdd_total(hdd_size)

    # Use insertdate as createdate
    createdate = parse_datetime(
        get_value(row_data, "insertdate")
    )

    if createdate is None:
        createdate = datetime.now()

    # Current PowerShell mbinfo value is used as description.
    # Change this mapping if you need the exact format from
    # the sample SQL Server record.
    description = get_value(row_data, "mbinfo")

    if description is not None:
        description = str(description).strip()

    createuser = "sys"

    device_columns = [
        "computername",
        "computersn",
        "devicetype",
        "description",
        "spacesize",
        "createdate",
        "createuser",
        "checkdate",
        "updatedate",
        "updateuser",
        "updatereason",
    ]

    query = sql.SQL(
        "INSERT INTO {}.{} ({}) VALUES ({})"
    ).format(
        sql.Identifier(DEVICE_SCHEMA),
        sql.Identifier(DEVICE_TABLE),
        sql.SQL(", ").join(
            sql.Identifier(column) for column in device_columns
        ),
        sql.SQL(", ").join(
            sql.Placeholder() for _ in device_columns
        )
    )

    # First record: DIMM_TOTAL
    dimm_values = [
        computername,
        computersn,
        "DIMM_TOTAL",
        description,
        dimm_total,
        createdate,
        createuser,
        None,
        None,
        None,
        None,
    ]

    cursor.execute(query, dimm_values)

    # Second record: HDD_TOTAL
    hdd_values = [
        computername,
        computersn,
        "HDD_TOTAL",
        description,
        hdd_total,
        createdate,
        createuser,
        None,
        None,
        None,
        None,
    ]

    cursor.execute(query, hdd_values)


# ============================================================
# 6. EXCEL ARCHIVE
# ============================================================

def archive_excel():
    """
    Move Excel to logs after all PENDING rows have
    successfully synchronized.
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    if not EXCEL_FILE.exists():
        raise FileNotFoundError(
            f"Excel file not found: {EXCEL_FILE}"
        )

    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")

    archive_name = f"IT_inventory_{timestamp}.xlsx"
    archive_path = LOG_DIR / archive_name

    shutil.move(str(EXCEL_FILE), str(archive_path))

    return archive_path


# ============================================================
# 7. INVENTORY SYNCHRONIZATION
# ============================================================

def sync_inventory(log_callback, progress_callback):
    """
    Synchronize PENDING rows.

    For every computer:
      - Insert main inventory record.
      - Insert DIMM_TOTAL record.
      - Insert HDD_TOTAL record.
      - Commit all three records together.
      - Update Excel status.
    """

    if not EXCEL_FILE.exists():
        raise FileNotFoundError(
            f"Cannot find Excel file: {EXCEL_FILE}"
        )

    conn = None
    wb = None
    ws = None

    success_count = 0
    failed_count = 0
    pending_rows = []

    try:
        log_callback("Connecting to PostgreSQL...")

        conn = get_db_connection()

        log_callback("PostgreSQL connected successfully.")

        wb = load_workbook(EXCEL_FILE)

        if WORKSHEET_NAME not in wb.sheetnames:
            raise ValueError(
                f"Worksheet '{WORKSHEET_NAME}' not found."
            )

        ws = wb[WORKSHEET_NAME]
        header_map = get_header_map(ws)

        required_headers = [
            "syncstatus",
            "synctime",
            "syncerror",
        ]

        for header in required_headers:
            if header not in header_map:
                raise ValueError(
                    f"Excel is missing column: {header}"
                )

        # Check required columns for main inventory data.
        for column in DB_COLUMNS:
            if column.lower() not in header_map:
                raise ValueError(
                    f"Excel is missing database column: {column}"
                )

        # Collect PENDING rows.
        for row_number in range(2, ws.max_row + 1):
            status = ws.cell(
                row=row_number,
                column=header_map["syncstatus"]
            ).value

            if str(status or "").strip().upper() == "PENDING":
                pending_rows.append(row_number)

        total_rows = len(pending_rows)

        log_callback(f"Found {total_rows} PENDING records.")

        if total_rows == 0:
            wb.close()
            wb = None
            conn.close()
            conn = None

            return {
                "success": 0,
                "failed": 0,
                "total": 0,
                "archived": False,
                "message": "No PENDING records found.",
            }

        for index, row_number in enumerate(pending_rows, start=1):
            computername = ws.cell(
                row=row_number,
                column=header_map.get("computername", 1)
            ).value

            log_callback(
                f"[{index}/{total_rows}] Processing {computername}..."
            )

            try:
                row_data = get_excel_data_as_dict(
                    ws,
                    row_number,
                    header_map
                )

                with conn.cursor() as cursor:
                    # Main inventory row
                    insert_data(cursor, row_data)

                    # DIMM_TOTAL + HDD_TOTAL rows
                    insert_device_data(cursor, row_data)

                # Commit all three records together.
                conn.commit()

                set_excel_value(
                    ws,
                    row_number,
                    header_map,
                    "SyncStatus",
                    "SYNCED"
                )

                set_excel_value(
                    ws,
                    row_number,
                    header_map,
                    "SyncTime",
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                )

                set_excel_value(
                    ws,
                    row_number,
                    header_map,
                    "SyncError",
                    None
                )

                success_count += 1

                log_callback(
                    f"SUCCESS: {computername} "
                    f"(Inventory + DIMM_TOTAL + HDD_TOTAL)"
                )

            except Exception as row_error:
                conn.rollback()

                set_excel_value(
                    ws,
                    row_number,
                    header_map,
                    "SyncStatus",
                    "ERROR"
                )

                set_excel_value(
                    ws,
                    row_number,
                    header_map,
                    "SyncTime",
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                )

                set_excel_value(
                    ws,
                    row_number,
                    header_map,
                    "SyncError",
                    str(row_error)[:2000]
                )

                failed_count += 1

                log_callback(
                    f"FAILED: {computername} - {row_error}"
                )

            # Save after every processed row.
            wb.save(EXCEL_FILE)

            progress_callback(
                index,
                total_rows,
                success_count,
                failed_count
            )

        # Close Excel and database before archiving.
        wb.close()
        wb = None

        conn.close()
        conn = None

        archived = False
        archive_path = None

        if failed_count == 0 and success_count == total_rows:
            archive_path = archive_excel()
            archived = True

            log_callback(
                f"Excel archived: {archive_path}"
            )
        else:
            log_callback(
                "Some records failed. Original Excel retained "
                "for investigation and retry."
            )

        return {
            "success": success_count,
            "failed": failed_count,
            "total": total_rows,
            "archived": archived,
            "archive_path": str(archive_path) if archive_path else None,
            "message": "Synchronization completed.",
        }

    finally:
        if wb:
            wb.close()

        if conn:
            conn.close()



# ============================================================
# 8. PREVIOUS GUI DESIGN
# ============================================================

class InventoryApp:

    def __init__(self, root):
        self.root = root
        self.root.title("IT INVENTORY SYNC")
        self.root.geometry("950x680")
        self.root.minsize(800, 580)

        self.root.configure(bg="#f3f4f6")

        self.style = ttk.Style()
        self.style.theme_use("clam")

        self.event_queue = queue.Queue()
        self.is_running = False

        self.success_count = 0
        self.failed_count = 0
        self.pending_count = 0

        self.setup_styles()
        self.create_widgets()

        self.root.after(100, self.process_queue)

        self.refresh_pending()
        self.check_database()

    # --------------------------------------------------------
    # STYLES
    # --------------------------------------------------------

    def setup_styles(self):

        self.style.configure(
            "TFrame",
            background="#f3f4f6"
        )

        self.style.configure(
            "TLabel",
            background="#f3f4f6",
            foreground="#111827",
            font=("Segoe UI", 10)
        )

        self.style.configure(
            "Header.TLabel",
            font=("Segoe UI", 19, "bold"),
            foreground="#111827"
        )

        self.style.configure(
            "SubHeader.TLabel",
            font=("Segoe UI", 10),
            foreground="#6b7280"
        )

        self.style.configure(
            "Card.TFrame",
            background="#ffffff",
            relief="flat"
        )

        self.style.configure(
            "CardTitle.TLabel",
            background="#ffffff",
            foreground="#6b7280",
            font=("Segoe UI", 9, "bold")
        )

        self.style.configure(
            "SuccessValue.TLabel",
            background="#ffffff",
            foreground="#16a34a",
            font=("Segoe UI", 22, "bold")
        )

        self.style.configure(
            "FailedValue.TLabel",
            background="#ffffff",
            foreground="#dc2626",
            font=("Segoe UI", 22, "bold")
        )

        self.style.configure(
            "PendingValue.TLabel",
            background="#ffffff",
            foreground="#2563eb",
            font=("Segoe UI", 22, "bold")
        )

        self.style.configure(
            "Action.TButton",
            font=("Segoe UI", 10, "bold"),
            padding=(15, 9)
        )

        self.style.configure(
            "TProgressbar",
            thickness=15,
            background="#2563eb",
            troughcolor="#e5e7eb",
            bordercolor="#e5e7eb"
        )

    # --------------------------------------------------------
    # MAIN UI
    # --------------------------------------------------------

    def create_widgets(self):

        main = ttk.Frame(self.root, padding=18)
        main.pack(fill="both", expand=True)

        # HEADER
        header = ttk.Frame(main)
        header.pack(fill="x", pady=(0, 15))

        ttk.Label(
            header,
            text="IT INVENTORY SYNC",
            style="Header.TLabel"
        ).pack(anchor="w")

        ttk.Label(
            header,
            text="Synchronize computer inventory data to PostgreSQL",
            style="SubHeader.TLabel"
        ).pack(anchor="w", pady=(3, 0))

        # DATABASE STATUS
        db_frame = ttk.Frame(main)
        db_frame.pack(fill="x", pady=(0, 12))

        ttk.Label(
            db_frame,
            text="PostgreSQL Database:",
            font=("Segoe UI", 10, "bold")
        ).pack(side="left")

        self.db_status_label = ttk.Label(
            db_frame,
            text="Checking...",
            foreground="#d97706",
            font=("Segoe UI", 10, "bold")
        )
        self.db_status_label.pack(side="left", padx=8)

        # STATISTIC CARDS
        stats_frame = ttk.Frame(main)
        stats_frame.pack(fill="x", pady=(0, 12))

        stats_frame.columnconfigure((0, 1, 2), weight=1)

        # SUCCESS CARD
        self.success_card = self.create_stat_card(
            stats_frame,
            "SUCCESS",
            "0",
            "SuccessValue.TLabel",
            0
        )

        # FAILED CARD
        self.failed_card = self.create_stat_card(
            stats_frame,
            "FAILED",
            "0",
            "FailedValue.TLabel",
            1
        )

        # PENDING CARD
        self.pending_card = self.create_stat_card(
            stats_frame,
            "PENDING",
            "0",
            "PendingValue.TLabel",
            2
        )

        # EXCEL INFORMATION
        excel_frame = ttk.LabelFrame(
            main,
            text=" Excel Information ",
            padding=12
        )
        excel_frame.pack(fill="x", pady=(0, 12))

        excel_frame.columnconfigure(1, weight=1)

        ttk.Label(
            excel_frame,
            text="File Name:",
            font=("Segoe UI", 9, "bold")
        ).grid(row=0, column=0, sticky="w", pady=3)

        self.excel_name_label = ttk.Label(
            excel_frame,
            text=EXCEL_FILE.name
        )
        self.excel_name_label.grid(
            row=0, column=1, sticky="w", padx=10
        )

        ttk.Label(
            excel_frame,
            text="File Path:",
            font=("Segoe UI", 9, "bold")
        ).grid(row=1, column=0, sticky="w", pady=3)

        ttk.Label(
            excel_frame,
            text=str(EXCEL_FILE),
            foreground="#2563eb"
        ).grid(row=1, column=1, sticky="w", padx=10)

        ttk.Label(
            excel_frame,
            text="Worksheet:",
            font=("Segoe UI", 9, "bold")
        ).grid(row=2, column=0, sticky="w", pady=3)

        ttk.Label(
            excel_frame,
            text=WORKSHEET_NAME
        ).grid(row=2, column=1, sticky="w", padx=10)

        # SYNC PROGRESS
        progress_frame = ttk.LabelFrame(
            main,
            text=" Sync Progress ",
            padding=12
        )
        progress_frame.pack(fill="x", pady=(0, 12))

        self.progress = ttk.Progressbar(
            progress_frame,
            mode="determinate",
            maximum=100
        )
        self.progress.pack(fill="x", pady=(3, 5))

        self.progress_label = ttk.Label(
            progress_frame,
            text="0%",
            font=("Segoe UI", 9, "bold")
        )
        self.progress_label.pack(anchor="e")

        # BUTTONS
        button_frame = ttk.Frame(main)
        button_frame.pack(fill="x", pady=(0, 12))

        self.insert_button = ttk.Button(
            button_frame,
            text="▶ INSERT DATA",
            style="Action.TButton",
            command=self.start_sync
        )
        self.insert_button.pack(side="left", padx=(0, 8))

        self.clear_button = ttk.Button(
            button_frame,
            text="CLEAR LOG",
            style="Action.TButton",
            command=self.clear_log
        )
        self.clear_button.pack(side="left", padx=8)

        self.refresh_button = ttk.Button(
            button_frame,
            text="REFRESH",
            style="Action.TButton",
            command=self.refresh_pending
        )
        self.refresh_button.pack(side="left", padx=8)

        # LOG AREA
        log_frame = ttk.LabelFrame(
            main,
            text=" Synchronization Log ",
            padding=8
        )
        log_frame.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            log_frame,
            bg="#111827",
            fg="#e5e7eb",
            insertbackground="#ffffff",
            font=("Consolas", 9),
            relief="flat",
            wrap="word",
            padx=10,
            pady=8,
            height=12
        )

        scrollbar = ttk.Scrollbar(
            log_frame,
            orient="vertical",
            command=self.log_text.yview
        )

        self.log_text.configure(
            yscrollcommand=scrollbar.set
        )

        self.log_text.pack(
            side="left",
            fill="both",
            expand=True
        )

        scrollbar.pack(side="right", fill="y")

        # LOG COLORS
        self.log_text.tag_configure(
            "INFO",
            foreground="#93c5fd"
        )

        self.log_text.tag_configure(
            "SUCCESS",
            foreground="#86efac"
        )

        self.log_text.tag_configure(
            "ERROR",
            foreground="#fca5a5"
        )

        self.log_text.tag_configure(
            "WARNING",
            foreground="#fcd34d"
        )

        self.log_text.configure(state="disabled")

        # FOOTER
        footer = ttk.Frame(main)
        footer.pack(fill="x", pady=(8, 0))

        self.footer_status = ttk.Label(
            footer,
            text="Ready",
            foreground="#16a34a",
            font=("Segoe UI", 9)
        )
        self.footer_status.pack(side="left")

        ttk.Label(
            footer,
            text="IT Inventory Management",
            foreground="#9ca3af",
            font=("Segoe UI", 9)
        ).pack(side="right")

    # --------------------------------------------------------
    # STATISTIC CARD
    # --------------------------------------------------------

    def create_stat_card(
        self,
        parent,
        title,
        value,
        value_style,
        column
    ):

        card = ttk.Frame(
            parent,
            style="Card.TFrame",
            padding=15
        )

        card.grid(
            row=0,
            column=column,
            sticky="nsew",
            padx=5
        )

        ttk.Label(
            card,
            text=title,
            style="CardTitle.TLabel"
        ).pack(anchor="w")

        value_label = ttk.Label(
            card,
            text=value,
            style=value_style
        )

        value_label.pack(anchor="w", pady=(5, 0))

        return value_label

    # --------------------------------------------------------
    # LOG
    # --------------------------------------------------------

    def add_log(self, message):

        timestamp = datetime.now().strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        upper = message.upper()

        if "FAILED" in upper or "ERROR" in upper:
            tag = "ERROR"

        elif "SUCCESS" in upper or "CONNECTED" in upper:
            tag = "SUCCESS"

        elif "WARNING" in upper or "RETAINED" in upper:
            tag = "WARNING"

        else:
            tag = "INFO"

        self.log_text.configure(state="normal")

        self.log_text.insert(
            "end",
            f"[{timestamp}] ",
            "INFO"
        )

        self.log_text.insert(
            "end",
            message + "\n",
            tag
        )

        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self):

        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

        self.add_log("Log cleared.")

    # --------------------------------------------------------
    # DATABASE CHECK
    # --------------------------------------------------------

    def check_database(self):

        self.db_status_label.configure(
            text="Checking...",
            foreground="#d97706"
        )

        def worker():
            success, message = check_database_connection()

            self.event_queue.put(
                ("db_status", success, message)
            )

        threading.Thread(
            target=worker,
            daemon=True
        ).start()

    # --------------------------------------------------------
    # REFRESH EXCEL INFORMATION
    # --------------------------------------------------------

    def refresh_pending(self):

        if self.is_running:
            return

        try:
            if not EXCEL_FILE.exists():
                self.pending_count = 0
                self.pending_card.configure(text="0")

                self.add_log("Excel file not found.")
                self.footer_status.configure(
                    text="Excel file not found",
                    foreground="#dc2626"
                )
                return

            wb = load_workbook(
                EXCEL_FILE,
                read_only=True,
                data_only=True
            )

            if WORKSHEET_NAME not in wb.sheetnames:
                wb.close()
                raise ValueError(
                    f"Worksheet {WORKSHEET_NAME} not found."
                )

            ws = wb[WORKSHEET_NAME]

            headers = get_header_map(ws)

            if "syncstatus" not in headers:
                wb.close()
                raise ValueError(
                    "SyncStatus column not found."
                )

            status_col = headers["syncstatus"]

            pending = 0

            for row_number in range(2, ws.max_row + 1):

                status = ws.cell(
                    row=row_number,
                    column=status_col
                ).value

                if str(status or "").strip().upper() == "PENDING":
                    pending += 1

            wb.close()

            self.pending_count = pending

            self.pending_card.configure(
                text=str(pending)
            )

            self.excel_name_label.configure(
                text=EXCEL_FILE.name
            )

            self.footer_status.configure(
                text="Ready",
                foreground="#16a34a"
            )

            self.add_log(
                f"Refresh completed. PENDING records: {pending}"
            )

        except Exception as error:

            self.add_log(f"ERROR: {error}")

    # --------------------------------------------------------
    # START SYNC
    # --------------------------------------------------------

    def start_sync(self):

        if self.is_running:
            return

        if not EXCEL_FILE.exists():
            messagebox.showerror(
                "File Not Found",
                f"Cannot find:\n{EXCEL_FILE}"
            )
            return

        if not messagebox.askyesno(
            "Confirm Synchronization",
            "Do you want to start synchronizing data?"
        ):
            return

        self.is_running = True

        self.insert_button.configure(state="disabled")
        self.refresh_button.configure(state="disabled")

        self.progress["value"] = 0
        self.progress_label.configure(text="0%")

        self.success_count = 0
        self.failed_count = 0

        self.success_card.configure(text="0")
        self.failed_card.configure(text="0")

        self.footer_status.configure(
            text="Synchronizing...",
            foreground="#2563eb"
        )

        self.add_log("======================================")
        self.add_log("Starting inventory synchronization...")
        self.add_log("Target: PostgreSQL")
        self.add_log("Tables: computerinfooffline")
        self.add_log("Device table: isms_autocheckdevicebase_offline")
        self.add_log("Device types: DIMM_TOTAL / HDD_TOTAL")
        self.add_log("======================================")

        threading.Thread(
            target=self.sync_worker,
            daemon=True
        ).start()

    def sync_worker(self):

        try:
            result = sync_inventory(
                log_callback=lambda message:
                    self.event_queue.put(("log", message)),

                progress_callback=lambda current, total, success, failed:
                    self.event_queue.put(
                        (
                            "progress",
                            current,
                            total,
                            success,
                            failed
                        )
                    )
            )

            self.event_queue.put(
                ("finished", result)
            )

        except Exception as error:

            self.event_queue.put(
                ("fatal_error", str(error))
            )

    # --------------------------------------------------------
    # QUEUE PROCESSING
    # --------------------------------------------------------

    def process_queue(self):

        try:

            while True:

                event = self.event_queue.get_nowait()
                event_type = event[0]

                if event_type == "log":

                    self.add_log(event[1])

                elif event_type == "db_status":

                    success = event[1]
                    message = event[2]

                    if success:

                        self.db_status_label.configure(
                            text="CONNECTED",
                            foreground="#16a34a"
                        )

                        self.add_log(
                            "SUCCESS: PostgreSQL connected."
                        )

                    else:

                        self.db_status_label.configure(
                            text="DISCONNECTED",
                            foreground="#dc2626"
                        )

                        self.add_log(
                            f"ERROR: PostgreSQL connection failed: {message}"
                        )

                elif event_type == "progress":

                    current = event[1]
                    total = event[2]
                    success = event[3]
                    failed = event[4]

                    percent = (
                        current / total * 100
                        if total else 0
                    )

                    self.progress["value"] = percent

                    self.progress_label.configure(
                        text=f"{percent:.1f}% ({current}/{total})"
                    )

                    self.success_card.configure(
                        text=str(success)
                    )

                    self.failed_card.configure(
                        text=str(failed)
                    )

                    self.pending_card.configure(
                        text=str(max(total - current, 0))
                    )

                elif event_type == "finished":

                    self.finish_sync(event[1])

                elif event_type == "fatal_error":

                    self.finish_error(event[1])

        except queue.Empty:
            pass

        self.root.after(100, self.process_queue)

    # --------------------------------------------------------
    # FINISH
    # --------------------------------------------------------

    def finish_sync(self, result):

        self.is_running = False

        self.insert_button.configure(state="normal")
        self.refresh_button.configure(state="normal")

        success = result["success"]
        failed = result["failed"]
        total = result["total"]

        self.success_card.configure(text=str(success))
        self.failed_card.configure(text=str(failed))

        self.pending_card.configure(
            text=str(max(total - success - failed, 0))
        )

        if total > 0:

            percent = success / total * 100

            self.progress["value"] = percent

            self.progress_label.configure(
                text=f"{percent:.1f}%"
            )

        self.add_log("--------------------------------------")
        self.add_log("Synchronization completed.")
        self.add_log(f"SUCCESS: {success}")
        self.add_log(f"FAILED: {failed}")

        if result["archived"]:

            self.add_log(
                f"SUCCESS: Excel archived to {result['archive_path']}"
            )

            self.footer_status.configure(
                text="Completed successfully",
                foreground="#16a34a"
            )

            self.pending_card.configure(text="0")

            messagebox.showinfo(
                "Synchronization Completed",
                "All records synchronized successfully."
            )

        elif total == 0:

            self.footer_status.configure(
                text="No pending records",
                foreground="#2563eb"
            )

        else:

            self.add_log(
                "WARNING: Excel retained because some records failed."
            )

            self.footer_status.configure(
                text="Completed with errors",
                foreground="#dc2626"
            )

            messagebox.showwarning(
                "Synchronization Completed",
                f"SUCCESS: {success}\n"
                f"FAILED: {failed}\n\n"
                "Excel file has been retained."
            )

        self.add_log("--------------------------------------")

    def finish_error(self, error):

        self.is_running = False

        self.insert_button.configure(state="normal")
        self.refresh_button.configure(state="normal")

        self.footer_status.configure(
            text="Synchronization failed",
            foreground="#dc2626"
        )

        self.add_log(f"ERROR: {error}")

        messagebox.showerror(
            "Synchronization Error",
            error
        )

        self.refresh_pending()


# ============================================================
# 9. APPLICATION ENTRY POINT
# ============================================================

def main():

    root = tk.Tk()

    app = InventoryApp(root)

    root.mainloop()


if __name__ == "__main__":
    main()