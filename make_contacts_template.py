"""Create Sauda_Contacts.xlsx -- the ONE place both lists are maintained.

Sheet 1 "Users"   : who may send messages to the bot (purchasers, admins)
Sheet 2 "Brokers" : where a sauda slip is sent automatically after booking

Run once to create the file; after that it is edited by hand in Excel.
"""
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

NAVY = "0D2A52"
GREY = "F3F5F8"
YELLOW = "FFFFCC"
BORDER = Side(style="thin", color="C6CCD4")


def _sheet(wb, title, headers, widths, legend, example, notes,
           text_cols=(2, 3), yn_col=None):
    ws = wb.create_sheet(title) if wb.sheetnames != ["Sheet"] \
        else wb.active
    ws.title = title
    # ---- legend row: what to edit ----
    ws["A1"] = legend
    ws["A1"].font = Font(name="Arial", size=10, bold=True, color=NAVY)
    ws.merge_cells(start_row=1, start_column=1,
                   end_row=1, end_column=len(headers))
    ws.row_dimensions[1].height = 30
    ws["A1"].alignment = Alignment(wrap_text=True, vertical="center")

    ws["A2"] = notes
    ws["A2"].font = Font(name="Arial", size=9, italic=True, color="6E7680")
    ws.merge_cells(start_row=2, start_column=1,
                   end_row=2, end_column=len(headers))
    ws.row_dimensions[2].height = 42
    ws["A2"].alignment = Alignment(wrap_text=True, vertical="center")

    # ---- header row ----
    hr = 4
    for i, h in enumerate(headers, 1):
        c = ws.cell(row=hr, column=i, value=h)
        c.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=NAVY)
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = Border(bottom=BORDER)
        ws.column_dimensions[get_column_letter(i)].width = widths[i - 1]
    ws.freeze_panes = ws.cell(row=hr + 1, column=1)

    # ---- one example row, clearly marked ----
    for i, v in enumerate(example, 1):
        c = ws.cell(row=hr + 1, column=i, value=v)
        c.font = Font(name="Arial", size=10, italic=True, color="6E7680")
        c.fill = PatternFill("solid", fgColor=YELLOW)
        c.alignment = Alignment(horizontal="left")
        c.border = Border(left=BORDER, right=BORDER, bottom=BORDER)
    ws.cell(row=hr + 1, column=len(headers)).comment = Comment(
        "EXAMPLE ROW — delete it once you have added real entries.\n"
        "The bot ignores rows whose Name starts with 'EXAMPLE'.",
        "Sauda Bot", height=90, width=260)

    # ---- blank, pre-formatted rows to type into ----
    for r in range(hr + 2, hr + 60):
        for i in range(1, len(headers) + 1):
            c = ws.cell(row=r, column=i)
            c.font = Font(name="Arial", size=10)
            c.border = Border(left=BORDER, right=BORDER, bottom=BORDER)
            if i in text_cols:
                # phone / @lid must stay TEXT: as a number Excel turns
                # 919748912345 into 9.19749E+11 and drops the value
                c.number_format = "@"
            if r % 2 == 0:
                c.fill = PatternFill("solid", fgColor=GREY)

    # phone and @lid columns as text, enforced with a warning
    dv = DataValidation(type="textLength", operator="greaterThan",
                        formula1="7", allow_blank=True,
                        showErrorMessage=False,
                        promptTitle="Format",
                        prompt="Phone: country code + number, e.g. "
                               "919748912345\n@lid: paste the full id, "
                               "e.g. 10000000000001@lid")
    for col in text_cols:
        L = get_column_letter(col)
        dv.add(f"{L}{hr + 1}:{L}{hr + 60}")
    ws.add_data_validation(dv)
    # Y/N dropdown on the LAST column (Active) of every sheet
    yn = DataValidation(type="list", formula1='"Y,N"', allow_blank=True,
                        showErrorMessage=True, errorTitle="Active",
                        error="Y or N")
    last = get_column_letter(yn_col or len(headers))
    yn.add(f"{last}{hr + 1}:{last}200")
    ws.add_data_validation(yn)
    return ws


def build(path: Path) -> Path:
    wb = Workbook()

    ws_users = _sheet(
        wb, "Users",
        ["Name", "Phone Number (with country code)", "WhatsApp @lid",
         "Role  (Head1 / Head2 / Head / Viewer / Support / Broker / Master Broker)", "Active (Y/N)"],
        [26, 30, 26, 30, 13],
        "USERS — who may message the bot, and WHAT they may do. "
        "Role decides the access level:  HEAD = books saudas (forward → "
        "OK → SAP), pulls any date's report and distributes it — full "
        "access.   VIEWER = may only view reports for a date or range.   "
        "BROKER = sends sauda requests and gets only his own slips "
        "and his own 'pending' / 'arrival' reports.",
        ["EXAMPLE — Ramesh Kumar", "919748912345",
         "10000000000001@lid", "Head", "Y"],
        "You may put SEVERAL ids in one cell (separate them with a comma, "
        "or one per line) when the same person messages from more than one "
        "number or device -- every one is honoured. Listing them on "
        "separate rows works equally well.   "
        "Pick the Role from the dropdown. Head1, Head2, Head3 = Heads in priority order (all get every request; whoever answers first decides). Support = Viewer who also gets every problem / issue message.   "
        "VIEWER = sees every broker's pending PO / arrival / slips / reports "
        "and today's requests, but cannot approve.   MASTER BROKER = may send "
        "sauda requests for ANY broker in SAP; he confirms the SAP details "
        "first, then the Heads approve as usual.   "
        "There must be at least one Head, or nobody can book.   "
        "Brokers do NOT need a row here — anyone in the Brokers sheet is a "
        "broker automatically; the Management sheet members are viewers "
        "automatically.   Phone Number: digits with country code, no +, "
        "no spaces.   @lid: paste the FULL id from 'Seen users' or the "
        "LID Extractor.   Active: N blocks the person without deleting "
        "the row.   Save the file — the bot picks it up within seconds.",
    )
    # dropdown on the Role column so the exact names cannot be mistyped
    role_dv = DataValidation(type="list", formula1='"Head1,Head2,Head3,Head,Viewer,Support,Broker,Master Broker"',
                             allow_blank=True, showErrorMessage=True,
                             errorTitle="Role",
                             error="Choose Head1, Head2, Head3, Head, Viewer, Support, Broker or Master Broker.",
                             promptTitle="Access level",
                             prompt="Head = approves requests, all reports\n"
                                    "Viewer = sees everything, decides nothing\n"
                                    "Broker = own requests, slips, reports\n"
                                    "Master Broker = requests for ANY SAP broker")
    role_dv.add("D5:D200")
    ws_users.add_data_validation(role_dv)
    # Y/N dropdowns on every sheet's Active column are added by _sheet

    _sheet(
        wb, "Brokers",
        ["Broker Code", "Broker Name (as in SAP)",
         "Phone Number (with country code)", "WhatsApp @lid",
         "Send Slip (Y/N)", "Multiple Brokers Code with Comma",
         "Multiple @lid with comma", "Multiple ph nos with comma", "Remarks"],
        [14, 34, 24, 24, 12, 26, 30, 30, 24],
        "BROKERS — who may send sauda requests, and where each slip is sent. "
        "Fill in the Broker Code (SAP vendor no.), the Broker Name and a "
        "Phone Number.",
        ["20000001", "EXAMPLE — EXAMPLE KUMAR TRADERS", "919812345678", "", "Y",
         "20000002, 20000003", "", "919812345679, 919812345670", ""],
        "Broker Code = the SAP vendor number; it is used as it is for slips "
        "and for the broker's 'pending' / 'arrival' reports (checked "
        "against the SAP vendor master -- a code SAP does not know, or "
        "whose SAP name differs from Broker Name, is refused and shown in "
        "'contacts check').   ONE NUMBER FOR SEVERAL BROKERS: write the "
        "other codes in 'Multiple Brokers Code' (comma), or give each "
        "broker its own row with the same number -- that number then sees "
        "all of them: one format per broker on 'sample', and every report "
        "combined, broker by broker.   ONE BROKER, SEVERAL NUMBERS: write "
        "them in 'Multiple ph nos' (comma) -- the slip goes to every one.   "
        "Phone Number is preferred: a @lid works only if that contact has "
        "messaged the bot before.   *Send Slip = N SWITCHES THE ROW OFF "
        "COMPLETELY*: no slip, no access (it overrides a Users-sheet row "
        "for the same number). Set it back to Y to restore.",
        text_cols=(1, 3, 4, 6, 7, 8), yn_col=5,
    )

    _sheet(
        wb, "Management",
        ["Name", "Phone Number (with country code)", "WhatsApp @lid",
         "Report Time (HH:MM)", "Active (Y/N)"],
        [26, 30, 26, 20, 13],
        "MANAGEMENT — receives the day's sauda report AUTOMATICALLY at the "
        "time given, every day. Fill in Name, a Phone Number or @lid, and "
        "the time.",
        ["EXAMPLE — Managing Director", "919800000001", "", "18:30", "Y"],
        "Report Time: 24-hour clock, HH:MM (18:30). Each row has its own "
        "time. The report covers that day up to the moment it is sent; if "
        "the bot was off at that time it sends as soon as it is back the "
        "same day, and never twice for the same day.   People here may "
        "also type 'report' to the bot themselves (viewer access).   "
        "Active: N pauses the row without deleting it.",
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


if __name__ == "__main__":
    import sys
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "Sauda_Contacts.xlsx")
    print("written:", build(out))
