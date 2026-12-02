import frappe
from frappe import _
from datetime import timedelta
import pandas as pd

status_map = {
    'Permission Request': 'PR', 'On Duty': 'OD', 'Half Day': 'HD', "Absent": "A", "Holiday": "HH",
    "Weekly Off": "WW", "Present": "P", "On Leave": "On Leave", "Work From Home": "WFH", 
    "Leave Without Pay": "LOP", "Casual Leave": "CL", "Earned Leave": "EL", "Sick Leave": "SL", 
    "Maternity Leave": 'MTL', "Medical Leave": 'MDL', "Privilege Leave": "PVL", 
    "Compensatory Off": "C-OFF", "ESI Leave": "ESI"
}

category_order = {
    "Staff": 1,
    "DT": 2,
    "ITI": 3,
    "GT": 4,
    "TT": 5,
    "CL (Access Card)": 6,
    "CL": 7, 
    "CL(Oneday)": 8,
    "Executive": 9,
    "Naps": 10,
    "New CL": 11,
    "New Staff": 12,
    "New Trainees": 13
}

def execute(filters=None):
    if not isinstance(filters, frappe._dict):
        filters = frappe._dict(filters or {})
    columns = get_columns(filters)
    data = get_data(filters)
    return columns, data

def get_columns(filters):
    columns = [
        _("Employee ID") + ":Data/:150", _("Employee Name") + ":Data/:200", _("Department") + ":Data/:150",
        _("Designation") + ":Data/:150", _("Work Station") + ":Data/:150", _("Employee Category") + ":Data/:150",
        _("DOJ") + ":Date/:100", _("") + ":Data/:150"
    ]
    
    # Precompute date range
    dates = pd.date_range(start=filters.from_date, end=filters.to_date)
    for date in dates:
        day = date.strftime('%d')
        month = date.strftime('%b')
        columns.append(_(f"{day}/{month}") + ":Data/:70")
    
    columns += [_("Present") + ":Data/:100", _('Half Day') + ':Data/:100', _("Absent") + ":Data/:100", _("Casual Leave") + ':Data/:100',
    _("Sick Leave") + ':Data/:100',_("Earned Leave") + ':Data/:100',_("Leave Without Pay") + ':Data/:100',_("Compensatory Off") + ':Data/:100',_("On Duty in Days") + ':Data/:100',_("On Duty in Hours") + ':Data/:100',_("Permission") + ':Data/:100',_("Miss IN Punch") + ':Data/:100',_("Miss OUT Punch") + ':Data/:100',_("Holiday") + ':Data/:100',
    _("Weekly Off")]
    
    return columns

def get_data(filters):
    data = []
    employees = get_employees(filters)
    employees = sorted(
        employees,
        key=lambda emp: category_order.get(emp.employee_category, 99)
    )
    if not employees:
        return data

    date_range = pd.date_range(start=filters.from_date, end=filters.to_date)
    attendance_data = fetch_attendance_data(filters, employees, date_range)
    holiday_data_new = fetch_holiday_data(employees)
    permission_data, perm_map = fetch_permission_data(filters, employees, date_range, attendance_data)

    # Batch fetch on duty applications
    od_names = list({att['on_duty_application'] for att in attendance_data.values() if att.get('on_duty_application')})
    od_map = {}
    if od_names:
        od_records = frappe.db.sql("""
            SELECT name, session, total_hourly
            FROM `tabOn Duty Application`
            WHERE name IN %s AND docstatus = 1
        """, (tuple(od_names),), as_dict=True)
        od_map = {r['name']: r for r in od_records}

    # Batch fetch leave applications
    employee_ids = tuple([emp.name for emp in employees])
    leave_records = frappe.db.sql("""
        SELECT name, employee, leave_type, from_date, to_date
        FROM `tabLeave Application`
        WHERE workflow_state = 'Approved'
          AND docstatus = 1
          AND employee IN %s
          AND to_date >= %s
          AND from_date <= %s
    """, (employee_ids, filters.from_date, filters.to_date), as_dict=True)

    leaves_by_emp_date = {}
    for lr in leave_records:
        cur_d = lr['from_date']
        while cur_d <= lr['to_date']:
            leaves_by_emp_date.setdefault((lr['employee'], cur_d), []).append((lr['name'], lr['leave_type']))
            cur_d += timedelta(days=1)

    for emp in employees:
        emp_data = process_employee_data(
            emp, date_range, attendance_data, holiday_data_new, permission_data,
            od_map, perm_map, leaves_by_emp_date
        )
        data.extend(emp_data)
       
    return data


def fetch_permission_data(filters, employees, date_range, attendance_data=None):
    employee_ids = tuple([emp.name for emp in employees])
    if not employee_ids:
        return {}, {}
    
    perm_requests = frappe.db.sql("""
        SELECT name, employee_id, permission_hour
        FROM `tabPermission Request`
        WHERE permission_date BETWEEN %s AND %s 
          AND employee_id IN %s
    """, (filters.from_date, filters.to_date, employee_ids), as_dict=True)
    perm_map = {p['name']: float(p['permission_hour'] or 0) for p in perm_requests}

    permission_hours = {}
    if attendance_data:
        for att in attendance_data.values():
            if att.get('permission') and att['permission'] in perm_map:
                emp_id = att['employee']
                permission_hours[emp_id] = permission_hours.get(emp_id, 0.0) + perm_map[att['permission']]
    else:
        attendance = frappe.db.sql("""
            SELECT employee, permission 
            FROM `tabAttendance`
            WHERE attendance_date BETWEEN %s AND %s 
            AND employee IN %s AND permission IS NOT NULL AND permission != ''
        """, (filters.from_date, filters.to_date, employee_ids), as_dict=True)
        for att in attendance:
            if att['permission'] in perm_map:
                emp_id = att['employee']
                permission_hours[emp_id] = permission_hours.get(emp_id, 0.0) + perm_map[att['permission']]
    
    return permission_hours, perm_map
    

def fetch_attendance_data(filters, employees, date_range):
    employee_ids = tuple([emp.name for emp in employees])
    if not employee_ids:
        return {}
    
    attendance = frappe.db.sql("""
        SELECT employee, attendance_date, status, in_time, out_time, shift, 
               over_time_hours, total_working_hours, leave_type, shift_status, 
               on_duty_application, permission, leave_application
        FROM `tabAttendance`
        WHERE attendance_date BETWEEN %s AND %s 
        AND employee IN %s AND docstatus != 2
    """, (filters.from_date, filters.to_date, employee_ids), as_dict=True)
    
    attendance_map = {(att['employee'], att['attendance_date']): att for att in attendance}
    return attendance_map

    
def fetch_holiday_data(employees):
    unique_hl = list({emp.holiday_list for emp in employees if emp.holiday_list})
    holidays_by_list = {}
    if unique_hl:
        all_holidays = frappe.db.sql("""
            SELECT parent, holiday_date, weekly_off, holiday_type
            FROM `tabHoliday`
            WHERE parent IN %s
        """, (tuple(unique_hl),), as_dict=True)
        for h in all_holidays:
            hl_dict = holidays_by_list.setdefault(h['parent'], {})
            hl_dict[h['holiday_date']] = h
            hl_dict[h['holiday_type']] = h
            hl_dict[h['weekly_off']] = h

    holiday_data = {}
    for emp in employees:
        holiday_data[emp.name] = holidays_by_list.get(emp.holiday_list, {})
        
    return holiday_data


def initialize_rows(emp):
    return (
        [emp.name, emp.employee_name, emp.department, emp.designation, emp.work_station or "-", emp.employee_category or "-", emp.date_of_joining, "Status"],
        ["", "", "", "", "", "", "", "In Time"],
        ["", "", "", "", "", "", "", "Out Time"],
        ["", "", "", "", "", "", "", "Shift"],
        ["", "", "", "", "", "", "", "Overtime"],
        ["", "", "", "", "", "", "", "Total Working Hours"]
    )


def process_employee_data(emp, date_range, attendance_data, holiday_data_new, permission_data,
                          od_map=None, perm_map=None, leaves_by_emp_date=None):
    if od_map is None: od_map = {}
    if perm_map is None: perm_map = {}
    if leaves_by_emp_date is None: leaves_by_emp_date = {}

    row1, row2, row3, row4, row5, row6 = initialize_rows(emp)
    total_present = total_half_day = total_absent = total_sick_leave = total_casual_leave = 0
    total_earned_leave = total_od = total_lwp = total_coff_leave = 0
    total_holiday = weekly_off = on_duty_hours = 0
    permission_hour = permission_data.get(emp.name, 0)
    miss_in = miss_out = 0

    doj = emp.date_of_joining
    relieving = getattr(emp, 'relieving_date', None)

    for date in date_range:
        d = date.date()
        att = attendance_data.get((emp.name, d))
        holiday = holiday_data_new.get(emp.name, {}).get(d)
        if holiday and doj and not (holiday['holiday_date'] >= doj):
            holiday = ''
        if holiday: 
            if relieving and not (relieving > holiday['holiday_date']):
                holiday = ''
        if holiday:
            if holiday['weekly_off']:
                weekly_off += 1
            else:
                total_holiday += 1
        if att:
            if relieving and relieving < d:
                row1.append('-')
                row2.append('-')
                row3.append('-')
                row4.append('-')
                row5.append('-')
                row6.append('-')
            else:
                status = process_attendance_status(
                    att, holiday, row1, relieving=relieving,
                    od_map=od_map, perm_map=perm_map, leaves_by_emp_date=leaves_by_emp_date
                )
                if att['status'] == 'Present' and not holiday:
                    total_present += 1
                if att.get('on_duty_application'):
                    od_info = od_map.get(att['on_duty_application'])
                    od = od_info['session'] if od_info else None
                    if od == 'First Half' and att['status'] == "Half Day" and not att['leave_type']:
                        total_od += 0.5
                        on_duty_hours += 4
                        if att['total_working_hours'] >= 4:
                            total_present += 0.5
                        else:  
                            total_absent += 0.5   
                    elif od == 'First Half' and att['status'] == "Half Day" and att['leave_type']:
                        total_od += 0.5
                        on_duty_hours += 4
                        if att['leave_type']:
                            leave = status_map.get(att['leave_type'], "")
                            if leave == 'CL':
                                total_casual_leave += 0.5
                            if leave == 'EL':
                                total_earned_leave += 0.5
                            if leave == 'LOP':
                                total_lwp += 0.5
                            if leave == 'SL':
                                total_sick_leave += 0.5
                            if leave == 'C-OFF':
                                total_coff_leave += 0.5
                    if od == 'Second Half' and att['status'] == "Half Day" and not att['leave_type']:
                        total_od += 0.5
                        on_duty_hours += 4
                        if att['total_working_hours'] >= 4:
                            total_present += 0.5  
                        else:  
                            total_absent += 0.5                    
                    elif od == 'Second Half' and att['status'] == "Half Day" and att['leave_type']:
                        total_od += 0.5
                        on_duty_hours += 4
                        if att['leave_type']:
                            leave = status_map.get(att['leave_type'], "")
                            if leave == 'CL':
                                total_casual_leave += 0.5
                            if leave == 'EL':
                                total_earned_leave += 0.5
                            if leave == 'LOP':
                                total_lwp += 0.5
                            if leave == 'SL':
                                total_sick_leave += 0.5
                            if leave == 'C-OFF':
                                total_coff_leave += 0.5
                    if od == 'Hourly':
                        total_hourly = od_info.get('total_hourly') if od_info else None
                        if total_hourly == '1 Hour':
                            on_duty_hours += 1
                        elif total_hourly == '2 Hours':
                            on_duty_hours += 2
                        elif total_hourly == '3 Hours':
                            on_duty_hours += 3
                        elif total_hourly == '4 Hours':
                            on_duty_hours += 4
                    if od == 'Full Day':
                        total_od += 1
                        on_duty_hours += 8
                if att['status'] == 'Half Day' and not holiday and not att.get('on_duty_application'):
                    if att['leave_type']:
                        if att['total_working_hours'] >= 4:
                            total_present += 0.5
                        else:  
                            total_absent += 0.5 
                        leave = status_map.get(att['leave_type'], "")
                        if leave == 'CL':
                            total_casual_leave += 0.5
                        if leave == 'EL':
                            total_earned_leave += 0.5
                        if leave == 'LOP':
                            total_lwp += 0.5
                        if leave == 'SL':
                            total_sick_leave += 0.5
                        if leave == 'C-OFF':
                            total_coff_leave += 0.5
                    else:
                        total_half_day += 0.5
                        total_absent += 0.5
                elif att['status'] == 'Half Day' and holiday and not att.get('on_duty_application'):
                    if att['leave_type']:
                        leave = status_map.get(att['leave_type'], "")
                        if leave == 'CL':
                            total_casual_leave += 0.5
                        if leave == 'EL':
                            total_earned_leave += 0.5
                        if leave == 'LOP':
                            total_lwp += 0.5
                        if leave == 'SL':
                            total_sick_leave += 0.5
                        if leave == 'C-OFF':
                            total_coff_leave += 0.5
                if att['status'] == 'Absent' and not holiday and not att.get('on_duty_application'):
                    total_absent += 1
                    
                if att['status'] == 'On Leave' and not holiday and not att.get('on_duty_application'):
                    app_leaves = leaves_by_emp_date.get((att['employee'], d), [])
                    filtered_leaves = [l for l in app_leaves if l[0] != att.get('leave_application')]
                    leave_count = len(filtered_leaves)
                    leave_type = filtered_leaves[0][1] if filtered_leaves else None
                    if leave_count == 1:
                        leave_type = status_map.get(leave_type, "")
                        leave = status_map.get(att['leave_type'], "")
                        if leave_type:
                            if leave_type == 'CL':
                                total_casual_leave += 0.5
                            if leave_type == 'EL':
                                total_earned_leave += 0.5
                            if leave_type == 'LOP':
                                total_lwp += 0.5
                            if leave_type == 'SL':
                                total_sick_leave += 0.5
                            if leave_type == 'C-OFF':
                                total_coff_leave += 0.5
                        if att['leave_type']:
                            if leave == 'CL':
                                total_casual_leave += 0.5
                            if leave == 'EL':
                                total_earned_leave += 0.5
                            if leave == 'LOP':
                                total_lwp += 0.5
                            if leave == 'SL':
                                total_sick_leave += 0.5
                            if leave == 'C-OFF':
                                total_coff_leave += 0.5
                    else:
                        leave = status_map.get(att['leave_type'], "")
                        if leave == 'CL':
                            total_casual_leave += 1
                        if leave == 'EL':
                            total_earned_leave += 1
                        if leave == 'LOP':
                            total_lwp += 1
                        if leave == 'SL':
                            total_sick_leave += 1
                        if leave == 'C-OFF':
                            total_coff_leave += 1
                elif att['status'] == 'On Leave' and holiday and not att.get('on_duty_application'):
                    app_leaves = leaves_by_emp_date.get((att['employee'], d), [])
                    filtered_leaves = [l for l in app_leaves if l[0] != att.get('leave_application')]
                    leave_count = len(filtered_leaves)
                    leave_type = filtered_leaves[0][1] if filtered_leaves else None
                    if leave_count == 1:
                        leave_type = status_map.get(leave_type, "")
                        leave = status_map.get(att['leave_type'], "")
                        if leave_type:
                            if leave_type == 'CL':
                                total_casual_leave += 0.5
                            if leave_type == 'EL':
                                total_earned_leave += 0.5
                            if leave_type == 'LOP':
                                total_lwp += 0.5
                            if leave_type == 'SL':
                                total_sick_leave += 0.5
                            if leave_type == 'C-OFF':
                                total_coff_leave += 0.5
                        if att['leave_type']:
                            if leave == 'CL':
                                total_casual_leave += 0.5
                            if leave == 'EL':
                                total_earned_leave += 0.5
                            if leave == 'LOP':
                                total_lwp += 0.5
                            if leave == 'SL':
                                total_sick_leave += 0.5
                            if leave == 'C-OFF':
                                total_coff_leave += 0.5
                    else:
                        leave = status_map.get(att['leave_type'], "")
                        if leave == 'CL':
                            total_casual_leave += 1
                        if leave == 'EL':
                            total_earned_leave += 1
                        if leave == 'LOP':
                            total_lwp += 1
                        if leave == 'SL':
                            total_sick_leave += 1
                        if leave == 'C-OFF':
                            total_coff_leave += 1
                if att['in_time'] and att['out_time']:
                    if att['in_time']:
                        row2.append(att['in_time'].strftime('%H:%M'))
                    if att['out_time']:
                        row3.append(att['out_time'].strftime('%H:%M'))
                elif not att['in_time'] and att['out_time']:
                    row2.append('M')
                    row3.append(att['out_time'].strftime('%H:%M'))
                    miss_in += 1
                elif not att['out_time'] and att['in_time']:
                    row2.append(att['in_time'].strftime('%H:%M'))
                    row3.append('M')
                    miss_out += 1
                else:
                    row2.append('-')
                    row3.append('-')
                if att['status'] == 'Absent' and holiday and not att['in_time'] and not att['out_time']:
                    row4.append('-')
                else:
                    row4.append(att['shift'] or att['shift_status'])
                row5.append(att['over_time_hours'] or '-')
                row6.append(att['total_working_hours'] or '-')
        else:
            append_holiday_or_default(holiday, row1, row2, row3, row4, row5, row6)

    finalize_row_data(row1, row2, row3, row4, row5, row6, total_present, total_half_day, total_absent,total_casual_leave,
    total_earned_leave,total_lwp, total_sick_leave,total_coff_leave,total_od,on_duty_hours, miss_in, miss_out,permission_hour,total_holiday,weekly_off)

    expected_len = 8 + len(date_range) + 15
    for row in [row1, row2, row3, row4, row5, row6]:
        while len(row) < expected_len:
            row.append('-')
        if len(row) > expected_len:
            del row[expected_len:]
    
    return [row1, row2, row3, row4, row5, row6]


def process_attendance_status(att, holiday, row1, relieving=None, od_map=None, perm_map=None, leaves_by_emp_date=None):
    if od_map is None: od_map = {}
    if perm_map is None: perm_map = {}
    if leaves_by_emp_date is None: leaves_by_emp_date = {}

    initial_len = len(row1)
    status = status_map.get(att['status'], "")
    leave = status_map.get(att['leave_type'], "")
    att_date = att['attendance_date']

    if relieving and relieving < att_date:
        row1.append('-')
    else:
        if status == "On Leave" and not att.get('on_duty_application'):
            app_leaves = leaves_by_emp_date.get((att['employee'], att_date), [])
            filtered_leaves = [l for l in app_leaves if l[0] != att.get('leave_application')]
            if filtered_leaves and len(filtered_leaves) == 1:
                leave_type = status_map.get(filtered_leaves[0][1], "")
                row1.append(f'{leave_type}-{leave}' or status)
            else:
                row1.append(leave or status)
        elif att.get('on_duty_application'):
            od_info = od_map.get(att['on_duty_application'])
            od = od_info['session'] if od_info else None
            if od == 'First Half':
                if att['status'] == "Half Day":
                    if att['leave_type']:
                        row1.append(f"OD/{leave}")
                    else:
                        if att['total_working_hours'] < 4:
                            row1.append('OD/A')
                        else:
                            row1.append('OD/P')
                if att['status'] == "Absent":
                    row1.append('OD/A')
                if att['status'] == "Present":
                    row1.append('OD/P')
            elif od == 'Second Half':
                if att['status'] == "Half Day": 
                    if att['leave_type']:
                        row1.append(f"{leave}/OD")
                    else:
                        if att['total_working_hours'] < 4:
                            row1.append('A/OD')
                        else:
                            row1.append('P/OD')
                if att['status'] == "Absent":
                    row1.append('A/OD')
                if att['status'] == "Present":
                    row1.append('P/OD')
            elif od == 'Full Day':
                if att['status'] == "Present":
                    row1.append('OD')
                else:
                    row1.append('OD')
            elif od == 'Hourly':
                total_hourly = od_info.get('total_hourly') if od_info else None
                total_hourly_value = 0
                if total_hourly == '1 Hour':
                    total_hourly_value += 1
                elif total_hourly == '2 Hours':
                    total_hourly_value += 2
                elif total_hourly == '3 Hours':
                    total_hourly_value += 3
                elif total_hourly == '4 Hours':
                    total_hourly_value += 4   
                if att['total_working_hours'] + total_hourly_value < 4:
                    row1.append('A')
                elif 4 <= (att['total_working_hours'] + total_hourly_value) < 8:
                    row1.append('HD')
                else:
                    row1.append('P')
            else:
                row1.append(status or 'OD')
        elif att['status'] == 'Absent' and not holiday and not att.get('permission') and not att.get('on_duty_application'):
            row1.append(status or '-')
        elif att['status'] == 'Absent' and holiday and not att.get('permission') and not att.get('on_duty_application'):
            if att['in_time'] and att['out_time']:  
                row1.append(status or '-')
            elif not att['in_time'] and att['out_time']:
                row1.append(status or '-')  
            elif att['in_time'] and not att['out_time']: 
                row1.append(status or '-')
            else:
                append_holiday_or_default_new(holiday, row1) 
        elif att['status'] == "Half Day" and att['leave_type'] and not att.get('on_duty_application'):
            if att.get('permission'):
                perm = float(perm_map.get(att['permission'], 0.0))
                perm_time = att['total_working_hours'] + perm
                if perm_time < 4:
                    row1.append(f"A-{leave}")
                else:
                    row1.append(f"P-{leave}")
            else:
                if att['total_working_hours'] < 4:
                    row1.append(f"A-{leave}")
                else:
                    row1.append(f"P-{leave}")
        elif att.get('permission') and not att['leave_type'] and not att.get('on_duty_application'):
            row1.append(f"{status}- P")
        else:
            row1.append(status or '-')

    if len(row1) == initial_len:
        row1.append(status or '-')
    elif len(row1) > initial_len + 1:
        del row1[initial_len + 1:]

    return status

# def update_totals(status, row1, total_present, total_half_day, total_absent, total_sick_leave):
#     if status == 'Present':
#         total_present += 1
#     elif status == 'Half Day':
#         total_half_day += 1
#     elif status == 'Absent':
#         total_absent += 1
#     elif status == 'On Leave':
#         total_sick_leave += 1
#     return total_present,total_half_day,total_absent,total_sick_leave

def append_holiday_or_default(holiday, row1, row2, row3, row4, row5, row6):
    if holiday:
        holiday_type = holiday.get('holiday_type', '-')
        row1.append(holiday['weekly_off'] and 'WW' or holiday_type)
    else:
        row1.append('-')
    row2.append('-')
    row3.append('-')
    row4.append('-')
    row5.append('-')
    row6.append('-')


def finalize_row_data(row1, row2, row3, row4, row5, row6, total_present, total_half_day, total_absent,total_casual_leave,total_earned_leave,total_lwp, total_sick_leave,total_coff_leave,total_od,on_duty_hours, miss_in, miss_out,permission_hour,total_holiday,weekly_off):
    row1.extend([total_present, total_half_day, total_absent,total_casual_leave, total_sick_leave,total_earned_leave,total_lwp,total_coff_leave,total_od,on_duty_hours,permission_hour, miss_in, miss_out,total_holiday,weekly_off])
    row2.extend(['-'] * 15)
    row3.extend(['-'] * 15)
    row4.extend(['-'] * 15)
    row5.extend(['-'] * 15)
    row6.extend(['-'] * 15)

def get_employees(filters):
    conditions = []
    if filters.employee:
        conditions.append(f"employee = '{filters.employee}'")
    if filters.designation:
        conditions.append(f"designation = '{filters.designation}'")
    if filters.department:
        conditions.append(f"department = '{filters.department}'")
    if filters.work_station:
        conditions.append(f"work_station = '{filters.work_station}'")
    if filters.employee_category:
        conditions.append(f"employee_category = '{filters.employee_category}'")
    
    query_conditions = " AND ".join(conditions) if conditions else '1=1'
    
    employees = frappe.db.sql(f"""
        SELECT name, employee_name, department, designation, date_of_joining, holiday_list, employee_category, work_station,
               NULL as relieving_date
        FROM `tabEmployee` 
        WHERE status = 'Active' AND {query_conditions}
    """, as_dict=True)
    
    left_employees = frappe.db.sql(f"""
        SELECT name, employee_name, department, designation, date_of_joining, holiday_list, employee_category, work_station,
               relieving_date
        FROM `tabEmployee` 
        WHERE status = 'Left' AND relieving_date >= '{filters.from_date}' AND {query_conditions}
    """, as_dict=True)
    
    employees.extend(left_employees)
    return employees
def append_holiday_or_default_new(holiday, row1):
    if holiday:
        holiday_type = holiday.get('holiday_type', '-')
        row1.append(holiday['weekly_off'] and 'WW' or holiday_type)
    else:
        row1.append('-')
