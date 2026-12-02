# Copyright (c) 2022, teampro and contributors
# For license information, please see license.txt
from re import S
from time import strftime, strptime
import frappe
import math
import pandas as pd
from frappe.model.document import Document
import frappe,os,base64
import requests
import datetime
import json,calendar
from johoku.mark_attendance import mark_wh_ot_with_employee,mark_att_present_with_employee,mark_att_with_employee
from datetime import datetime,timedelta,date,time
import datetime as dt
from frappe.utils import cint,today,flt,date_diff,add_days,add_months,date_diff,getdate,formatdate,cint,cstr
from frappe.desk.notifications import delete_notification_count_for
from frappe.utils import cstr, cint, getdate,get_first_day, get_last_day, today,get_datetime
from frappe import _
from frappe.utils import nowdate


class MissPunchApplication(Document):
    def on_submit(self):
        # frappe.db.set_value('Miss Punch Application',self.name,'approved_by',frappe.session.user)
        if self.workflow_state == "Approved":
            self.apply_miss_punch_to_attendance()

    def on_update_after_submit(self):
        if self.workflow_state == "Approved":
            self.apply_miss_punch_to_attendance()
        elif self.workflow_state == "Rejected":
            self.revert_miss_punch_from_attendance()

    def revert_miss_punch_from_attendance(self):
        att = frappe.db.exists('Attendance',{'attendance_date':self.date,'employee':self.employee,'docstatus':('!=',2)})
        if not att:
            return
        if frappe.db.get_value('Attendance',att,'miss_punch') != self.name:
            return
        frappe.db.set_value('Attendance',att,'miss_punch','')
        frappe.db.set_value('Attendance',att,'status','Absent')
        frappe.db.set_value('Attendance',att,'working_total_hours',"00:00")
        frappe.db.set_value('Attendance',att,'total_working_hours','0')
        frappe.db.set_value('Attendance',att,'over_time_hours','0')
        frappe.db.set_value('Attendance',att,'extra_hours','00:00')
        if self.in_punch==1:
            frappe.db.set_value('Attendance',att,'in_time',None)
            frappe.db.set_value('Attendance',att,'att_in_time',None)
        if self.out_punch==1:
            frappe.db.set_value('Attendance',att,'out_time',None)
            frappe.db.set_value('Attendance',att,'att_out_time',None)
            if self.shift == '1':
                mark_att_with_employee(self.date,self.date,self.employee)
            else:
                to_date = add_days(self.date,1)
                mark_att_with_employee(self.date,to_date,self.employee)
        frappe.db.commit()

    def apply_miss_punch_to_attendance(self):
        total_working_hr = self.validate()
        total_working_hours = total_working_hr[0]['working_hours']
        total_wh = total_working_hr[0]['wh']
        extra_hr = total_working_hr[0]['extra_hours']
        ot_hr = total_working_hr[0]['overtime_hours']
        att_doc = frappe.db.exists("Attendance",{"attendance_date":self.date,"employee":self.employee,"docstatus":["!=",2]})
        if att_doc:
            att = frappe.get_doc("Attendance",att_doc)
        else:
            att = frappe.new_doc("Attendance")
            att.employee = self.employee
            att.attendance_date = self.date
            att.save(ignore_permissions=True)
            att.reload()

        frappe.db.set_value("Attendance",att.name,'in_time',self.in_time)
        frappe.db.set_value("Attendance",att.name,'out_time',self.out_time)
        att.in_time = self.in_time
        att.out_time = self.out_time
        frappe.db.set_value("Attendance",att.name,'att_in_time',self.in_time)
        frappe.db.set_value("Attendance",att.name,'att_out_time',self.out_time)
        frappe.db.set_value("Attendance",att.name,'attended_shift',self.shift)
        frappe.db.set_value("Attendance",att.name,'shift',self.shift)
        if self.in_time and self.out_time:
            frappe.db.set_value("Attendance",att.name,'shift_status',self.shift)
        if self.in_punch:
            frappe.db.set_value("Attendance",att.name,'late_entry',0)
            frappe.db.set_value("Attendance",att.name,'late_entry_time','00:00:00')
        if self.out_punch:
            frappe.db.set_value("Attendance",att.name,'early_exit',0)
            frappe.db.set_value("Attendance",att.name,'early_out_time','00:00:00')

        # Format working_total_hours nicely (e.g. "09:03")
        try:
            total_sec = int(total_working_hours.total_seconds())
            twh_str = f"{total_sec // 3600:02d}:{(total_sec % 3600) // 60:02d}"
        except Exception:
            twh_str = str(total_working_hours)

        frappe.db.set_value("Attendance",att.name,'working_total_hours',twh_str)
        frappe.db.set_value("Attendance",att.name,'total_working_hours',total_wh)
        frappe.db.set_value("Attendance",att.name,'extra_hours',extra_hr)
        frappe.db.set_value("Attendance",att.name,'over_time_hours',ot_hr)

        assigned_shift = att.assigned_shift or frappe.db.get_value("Shift Assignment", {"employee": self.employee, "start_date": self.date, "docstatus": 1}, "shift_type")
        if assigned_shift:
            frappe.db.set_value("Attendance", att.name, 'assigned_shift', assigned_shift)
            if assigned_shift == self.shift:
                frappe.db.set_value("Attendance", att.name, 'shift_matched_or_unmatched', 'Matched')
            else:
                frappe.db.set_value("Attendance", att.name, 'shift_matched_or_unmatched', 'Unmatched')
        else:
            frappe.db.set_value("Attendance", att.name, 'shift_matched_or_unmatched', 'Matched')

        frappe.db.set_value("Attendance",att.name,'miss_punch',self.name)
        att.miss_punch = self.name

        # Calculate shift hours & status
        get_shift_hours = frappe.db.get_value('Shift Type', {'name': self.shift}, ['total_shift_hours'])
        if get_shift_hours:
            ftr = [3600, 60, 1]
            total_shift_hours = datetime.strptime(str(get_shift_hours), '%Y-%m-%d %H:%M:%S').time()
            shift_hr = sum([a*b for a, b in zip(ftr, map(int, str(total_shift_hours).split(':')))])
            shift_wh = round(shift_hr / 3600, 1)
            half_wh = round(shift_wh / 2, 1)
        else:
            shift_wh = 8.0
            half_wh = 4.0

        perm_hours = 0
        perm = frappe.db.get_value("Permission Request", {"name": att.permission, "docstatus": 1}, "permission_hour")
        if perm:
            perm_hours = int(perm)
        effective_wh = total_wh + perm_hours

        if total_wh >= shift_wh:
            new_status = 'Present'
        elif total_wh >= half_wh:
            new_status = 'Present' if effective_wh >= shift_wh else 'Half Day'
        else:
            new_status = 'Half Day' if effective_wh >= half_wh else 'Absent'

        # If shift is unmatched with assigned shift, mark absent as per company policy
        if assigned_shift and assigned_shift != self.shift:
            new_status = 'Absent'

        frappe.db.set_value("Attendance", att.name, 'status', new_status)
        frappe.db.set_value("Attendance", att.name, 'docstatus', 1)
        frappe.db.commit()
            # if att.docstatus==0:
            #     frappe.errprint("Test")
            #     if att.status == 'Present':
            #         frappe.db.set_value("Attendance",att.name,'docstatus',1)
              
    def validate(self):
        
        if self.is_new():
            user_roles = frappe.get_roles(frappe.session.user)
            hr = "Miss Punch" in user_roles
            admin = "Administrator" in user_roles
            if (not hr):
                allowed_days = 3
                current_date = today()
                if isinstance(current_date, str):
                    current_date = datetime.strptime(current_date, "%Y-%m-%d").date()
                earliest_allowed = add_days(current_date, -3)
                if isinstance(self.date, str):
                    miss_date = datetime.strptime(self.date, "%Y-%m-%d").date()
                else:
                    miss_date = self.date
                    
                if miss_date < earliest_allowed:
                    frappe.throw(
                        _("Miss Punch Application are allowed only for up to the previous {0} working days.")
                        .format(allowed_days)
                        )
            if frappe.db.exists("Miss Punch Application",{'employee':self.employee,'date':self.date,'docstatus':['!=',2],'name':['!=',self.name]}):
                frappe.throw(f"Already another application found for <b>{self.employee}</b> on <b>{self.date}</b> ")
        datalist = []
        data = {}
        in_time_str = str(self.in_time)
        out_time_str = str(self.out_time)

        if len(in_time_str.split(':')) == 2:  
            in_time_str += ":00"
        if len(out_time_str.split(':')) == 2:  
            out_time_str += ":00"

        try:
            in_time = datetime.strptime(in_time_str, '%Y-%m-%d %H:%M:%S')
            out_time = datetime.strptime(out_time_str, '%Y-%m-%d %H:%M:%S')
        except ValueError as e:
            raise ValueError(f"Invalid time format: {str(e)}")
        working_hours = out_time - in_time
        if working_hours.total_seconds() < 0:
            frappe.throw(_("Out Time must be later than In Time."))
        wh = round(working_hours.total_seconds()/3600,1)
        shift_end_time = frappe.db.get_value('Shift Type',self.shift,'end_time')
        shift_end_time = pd.to_datetime(str(shift_end_time)).time()
        get_date_time = get_datetime(self.out_time)
        shift_end_date = getdate(self.date)
        if self.shift in ('2', '3'):
            shift_end_date = add_days(shift_end_date, 1)
        shift_end_datetime = datetime.combine(shift_end_date,shift_end_time)
        get_shift_hours = frappe.db.get_value('Shift Type',{'name':self.shift},['total_shift_hours'])
        total_shift_hours = (get_datetime(get_shift_hours)).time()
        shift_seconds = (total_shift_hours.hour * 3600) + (total_shift_hours.minute * 60) + total_shift_hours.second
        if shift_end_datetime:
            extra_hours = pd.to_datetime('00:00').time()  
            overtime_hours = 0 
            extra_hours_formatted = "00:00"
            if get_date_time > shift_end_datetime:
                if working_hours.total_seconds() > shift_seconds:
                    extra_hours = get_date_time - shift_end_datetime
                    total_seconds = extra_hours.total_seconds()
                    hours = int(total_seconds // 3600)
                    minutes = int((total_seconds % 3600) // 60)
                    extra_hours_formatted = f"{hours:02}:{minutes:02}"
                    extras = round(total_seconds/3600,1)
                    if extras > 1:
                        overtime_hours = math.floor(extras * 2) / 2
                    frappe.errprint(extras)
        # Miss Punch Restriction
        if self.is_new():
            start_of_month = nowdate()[:7] + "-01"
            miss_punch_count = frappe.db.count(
                "Miss Punch Application",
                filters={
                    "employee": self.employee,
                    "date": ["between", [start_of_month, nowdate()]],
                    "workflow_state": ['not in', ('Cancelled', 'Rejected')]
                },
            )

            user_roles = frappe.get_roles(frappe.session.user)
            hr = "Miss Punch" in user_roles
            admin = "Administrator" in user_roles

            if miss_punch_count >= 3 and not hr:
                frappe.throw("You have already submitted 3 Miss Punch applications this month.")
            if miss_punch_count >=3 and admin:
                frappe.throw("Administrator is not allowed to apply more than 3 miss punch")



        data.update({
            'working_hours':working_hours,
            'wh':wh,
            'extra_hours':extra_hours_formatted,
            'overtime_hours':overtime_hours  
        })   
        datalist.append(data.copy())         
        return datalist    
    
    def on_cancel(self):
        att = frappe.db.exists('Attendance',{'attendance_date':self.date,'employee':self.employee})
        if att:
            frappe.db.set_value('Attendance',att,'miss_punch','')  
            frappe.db.set_value('Attendance',att,'status','Absent')  
            frappe.db.set_value('Attendance',att,'working_total_hours',"00:00")             
            frappe.db.set_value('Attendance',att,'total_working_hours','0')
            if self.in_punch==1:
                frappe.db.set_value('Attendance',att,'in_time',None)         
            if self.out_punch==1:
                frappe.db.set_value('Attendance',att,'out_time',None)  
                if self.shift == '1':
                    mark_att_with_employee(self.date,self.date,self.employee)
                else:
                    to_date = add_days(self.date,1)
                    mark_att_with_employee(self.date,to_date,self.employee)
                

@frappe.whitelist()
def apply_miss_punch(name):
    doc = frappe.get_doc("Miss Punch Application", name)
    doc.apply_miss_punch_to_attendance()
    frappe.db.commit()
    return "ok"

@frappe.whitelist()
def update_approval_role(workflow_state,name):
    if workflow_state == 'HOD Pending':
        frappe.db.set_value('Miss Punch Application',{'name':name}, 'approver_role', 'HOD')
    elif workflow_state == 'TL Pending':
        frappe.db.set_value('Miss Punch Application',{'name':name}, 'approver_role', 'TL')
    elif workflow_state == 'HR Pending':
        frappe.db.set_value('Miss Punch Application',{'name':name}, 'approver_role', 'HR Manager')
    elif workflow_state == 'Director Pending':
        frappe.db.set_value('Miss Punch Application',{'name':name}, 'approver_role', 'Director')
    elif workflow_state == 'MD Pending':
        frappe.db.set_value('Miss Punch Application',{'name':name}, 'approver_role', 'MD')
    elif workflow_state in ['Approved', 'Rejected']:
        frappe.db.set_value('Miss Punch Application',{'name':name}, 'approved_by', frappe.session.user)
        if workflow_state == 'Approved':
            apply_miss_punch(name)
        elif workflow_state == 'Rejected':
            doc = frappe.get_doc("Miss Punch Application", name)
            doc.revert_miss_punch_from_attendance()
    return "ok"    
    
    
    
       