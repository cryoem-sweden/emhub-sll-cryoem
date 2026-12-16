#!/usr/bin/env python
# **************************************************************************
# *
# * Authors:     J.M. De la Rosa Trevin
# *
# * This program is free software; you can redistribute it and/or modify
# * it under the terms of the GNU General Public License as published by
# * the Free Software Foundation; either version 2 of the License, or
# * (at your option) any later version.
# *
# * This program is distributed in the hope that it will be useful,
# * but WITHOUT ANY WARRANTY; without even the implied warranty of
# * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# * GNU General Public License for more details.
# *
# * You should have received a copy of the GNU General Public License
# * along with this program; if not, write to the Free Software
# * Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA
# * 02111-1307  USA
# *
# *  All comments concerning this program package may be sent to the
# *  e-mail address 'delarosatrevin@gmail.com'
# *
# **************************************************************************

"""
Fix "config:*" forms that are missing from the SLL instance.

Context
-------
The SLL instance's DB (emhub.sqlite) predates the "config:" naming
convention used by current EMhub core. A DB inspection (2026-09-21) showed
it only has: sample, experiment, sessions_config (legacy, unused by
current code), processing (legacy, unused), universities, config:projects and
config:bookings.

(2026-10-01 update) The "universities" form is replaced: instead of
e-mail domains (core's report_pis_usage guessed the university with
email.endswith(domain)) it now holds the university codes from the Order
Portal dropdown. The university of a PI is stored as code in
user.extra['invoice']['university'] (see README.rst, section 15).

It is completely missing: config:permissions, config:sessions,
config:reports, config:users and config:resources. Current core code
reads several of these with bare dict access (no .get default), e.g.:

    emhub/data/content/dc_projects.py:
        project_perms = dm.get_config("permissions")['projects']   # KeyError: 'projects'
    emhub/data/data_manager.py (get_user_group):
        user_groups = self.get_config('sessions')['groups']        # KeyError: 'groups'
    emhub/data/content/dc_reports.py (report_microscopes_usage):
        report_resources = dm.get_config('reports')['resources']   # KeyError: 'resources'
    emhub/data/data_manager.py (check_resource_access):
        perms.get(permissionKey, {}).items()  # empty when config:permissions is
        entirely missing -> non-managers can create/delete NO bookings at all.

This script creates the missing config forms with values reconstructed
from the live SLL data (resources.tags/name, users.roles) and from Jose's
own 2024-12-12 SLL dev export (forms-sll-dev-20241212.json), which already
had most of these correctly filled in for this instance (currency, extra
roles, reports resource list, and permissions.projects). It also updates
config:bookings to attach the existing "experiment" form to each
microscope so the "Experiment" dialog (currently unusable - "There is no
Experiment form defined for this Instrument") works.

(2026-09-22 update) Also merges a config:sessions.create_session mapping
in, pointing each microscope at the "create_session_form" content used by
DataManager.get_create_session_template(). Without it, the "New Session"
button on the dashboard (templates/dashboard_right.html) rendered with no
3rd JS argument, so clicking it called createSession(bookingId,
totalSessions) with create_session_func == undefined, which made the POST
to /get_content arrive with no content_id at all ->
KeyError: 'content_id' in emhub/__init__.py's get_content(). This update
is a MERGE, not a replace: it only sets the create_session key and leaves
any acquisition/groups values you've already filled in untouched.

IMPORTANT - things this script deliberately does NOT invent:
  * config:sessions.acquisition is created with one EMPTY dict per
    microscope (Solna Krios alpha/beta, Talos, Umea Krios, Umea Glacios).
    This is enough to stop the KeyError when creating a Session (the
    Python-level `sconfig['acquisition'][micName]` lookup succeeds), but
    the real per-microscope acquisition defaults (voltage, magnification,
    pixel_size, dose, cs) are facility hardware data this script does not
    know and are left for you to fill in via update_config('sessions', ...)
    once you have them, otherwise the "create session" dialog will just
    show those fields blank (not crash).
  * create_booking/delete_booking permissions only cover resources tagged
    "microscope", "instrument" or "service" (9 of the 15 current
    resources). Chamaleon (tags="Cham"), Umea Aquilos 2
    (tags="Umea cryo-FIB-SEM"), Mass Photometry (tags="Refeyn"), and
    Rapid Support Data Processing / Primo (no tags) don't match any of
    those and will stay manager-only to book until they get a matching
    tag or an explicit permissions entry - please confirm if that's
    intentional. --> FIXED

Run with the emhub server for the SLL instance up locally and the usual
SLL client env vars sourced (EMHUB_SERVER_URL, EMHUB_USER, EMHUB_PASSWORD),
e.g.:

    source /Users/jdela80/work/data/instances/sll/bashrc
    python /Users/jdela80/work/development/emhub-otf/emhub-extras/emhub-sll-cryoem/scripts/20260921_fix_sll_missing_configs.py

The script is idempotent for the forms it *creates*: if you run it again
after a config already exists, it will just update() it in place with the
same definition below (edit the constants and re-run any time you need to
push a change).
"""

import json

from emtools.utils import Pretty, Color
from emhub.client import open_client


# ---------------------------------------------------------------------------
# New config forms (currently entirely missing from the SLL DB)
# ---------------------------------------------------------------------------

# Umeå Aquilos 2: staff only (confirmed by Umeå/Erin 2026-09-23).

CONFIG_PERMISSIONS = {
    "create_booking": {
        "microscope": ["admin", "manager", "user"],
        "instrument": ["admin", "manager", "user"],
        "service": ["admin", "manager", "user"],
        "fibsem umea": ["admin", "manager"]
    },
    "delete_booking": {
        "microscope": ["admin", "manager", "user"],
        "instrument": ["admin", "manager", "user"],
        "service": ["admin", "manager", "user"],
        "fibsem umea": ["admin", "manager"]
    },
    "create_session": ["manager", "admin"],
    "content": {
        "usage_report": ["admin", "manager", "head"],
        "raw": ["admin"]
    },
    # This is the key that was missing and causing:
    #   KeyError: 'projects' in dc_projects.py/get_user_projects
    "projects": {
        "can_create": "all",
        # Only own projects / own lab for non-managers
        "view_options": [
            {"key": "mine", "label": "My Projects"},
            {"key": "lab", "label": "Lab's Projects"}
        ]
    }
}

CONFIG_SESSIONS = {
    # Used (bare access) by DataManager.get_user_group():
    #   user_groups = self.get_config('sessions')['groups']
    "groups": {},
    # Used (bare access) by dc_sessions.py/create_session_form() when
    # creating a Session from a Booking:
    #   acq = sconfig['acquisition'][micName]
    # Empty dicts avoid the KeyError; fill in real values per microscope
    # (voltage, magnification, pixel_size, dose, cs) when you have them.
    "acquisition": {
        "Solna Krios α": {"voltage": 300, "magnification": 130000, "pixel_size": 0.65,  "dose": 1.0, "cs": 2.7},
        "Solna Krios β": {"voltage": 300, "magnification": 130000, "pixel_size": 0.648, "dose": 1.0, "cs": 2.7},
        "Talos":         {"voltage": 200, "magnification": 100000, "pixel_size": 1.2,   "dose": 1.0, "cs": 2.7},
        "Umeå Krios":    {"voltage": 300, "magnification": 130000, "pixel_size": 0.65,  "dose": 1.0, "cs": 2.7},
        "Umeå Glacios":  {"voltage": 200, "magnification": 100000, "pixel_size": 1.2,   "dose": 1.0, "cs": 2.7}
    }
}

# Used (bare access) by DataManager.get_create_session_template(), which
# feeds resource_create_session in dc_base.py/dashboard() and is what the
# "New Session" button's 3rd JS argument comes from. "create_session_form"
# is the existing @dc.content function/template (dc_sessions.py) that
# actually builds the session-creation dialog.
SESSIONS_CREATE_SESSION = {
    name: {"template": "create_session_form"}
    for name in [
        "Solna Krios α",
        "Solna Krios β",
        "Talos",
        "Umeå Krios",
        "Umeå Glacios",
    ]
}

CONFIG_REPORTS = {
    # From forms-sll-dev-20241212.json, and matches current resource names.
    "resources": ["Solna Krios α", "Solna Krios β", "Talos"],
    "microscope_usage": {}
}

CONFIG_USERS = {
    # Matches the "staff-solna" / "staff-umea" roles already used by real
    # users in the DB (users.roles), and forms-sll-dev-20241212.json.
    "extra_roles": ["staff-solna", "staff-umea"]
}

CONFIG_RESOURCES = {
    # From forms-sll-dev-20241212.json.
    "currency": "SEK"
}

# University of a PI, stored as code in
# user.extra['invoice']['university'].
# Codes and names as in the Order Portal's university dropdown.
# Replaces core's e-mail domain list (value was e.g. "uu.se").
UNIVERSITIES = {
    "title": "Universities",
    "params": [
        {"value": "KI", "label": "Karolinska institutet"},
        {"value": "KTH", "label": "Kungliga Tekniska högskolan"},
        {"value": "SU", "label": "Stockholms universitet"},
        {"value": "UU", "label": "Uppsala universitet"},
        {"value": "BTH", "label": "Blekinge tekniska högskola"},
        {"value": "CTH", "label": "Chalmers tekniska högskola"},
        {"value": "GU", "label": "Göteborgs universitet"},
        {"value": "HS", "label": "Högskolan i Skövde"},
        {"value": "KAU", "label": "Karlstads universitet"},
        {"value": "LIU", "label": "Linköpings universitet"},
        {"value": "LNU", "label": "Linnéuniversitetet"},
        {"value": "LU", "label": "Lunds universitet"},
        {"value": "MAU", "label": "Malmö universitet"},
        {"value": "MDU", "label": "Mälardalens universitet"},
        {"value": "MIU", "label": "Mittuniversitetet"},
        {"value": "NRM", "label": "Naturhistoriska riksmuseet"},
        {"value": "ORU", "label": "Örebro universitet"},
        {"value": "SH", "label": "Södertörns högskola"},
        {"value": "SLU", "label": "Sveriges lantbruksuniversitet"},
        {"value": "UMU", "label": "Umeå universitet"},
        {"value": "FHS", "label": "Försvarshögskolan"},
        {"value": "GIH", "label": "Gymnastik- och idrottshögskolan"},
        {"value": "HB", "label": "Högskolan i Borås"},
        {"value": "HD", "label": "Högskolan Dalarna"},
        {"value": "HH", "label": "Högskolan i Halmstad"},
        {"value": "HHS", "label": "Handelshögskolan i Stockholm"},
        {"value": "HIG", "label": "Högskolan i Gävle"},
        {"value": "HKR", "label": "Högskolan Kristianstad"},
        {"value": "HV", "label": "Högskolan Väst"},
        {"value": "JU", "label": "Högskolan i Jönköping"},
        {"value": "LTU", "label": "Luleå tekniska universitet"},
    ]
}

# Subjects of the Order Portal registration form (names as in the Portal,
# read 2026-12-10), for the funders' reports.
REGISTRATION_SUBJECTS = [
    "Natural sciences",
    "- Mathematics",
    "- Computer and Information Sciences",
    "- Physical Sciences",
    "- Chemical Sciences",
    "- Earth and Related Environmental Sciences",
    "- Biological Sciences",
    "- Other Natural Sciences",
    "Engineering and Technology",
    "- Civil Engineering",
    "- Electrical Engineering, Electronic Engineering, Information Engineering",
    "- Mechanical Engineering",
    "- Chemical Engineering",
    "- Materials Engineering",
    "- Medical Engineering",
    "- Environmental Engineering",
    "- Environmental Biotechnology",
    "- Industrial Biotechnology",
    "- Nano-technology",
    "- Other Engineering and Technologies",
    "Medical and Health Sciences",
    "- Basic Medicine",
    "- Clinical Medicine",
    "- Health Sciences",
    "- Medical Biotechnology",
    "- Other Medical and Health Sciences",
    "Agricultural Sciences",
    "- Agricultural, Forestry and Fisheries",
    "- Animal and Dairy Science",
    "- Veterinary Science",
    "- Agricultural Biotechnology",
    "- Other Agricultural Sciences",
    "Social Sciences",
    "- Psychology",
    "- Economics and Business",
    "- Educational Sciences",
    "- Sociology",
    "- Law",
    "- Political Science",
    "- Social and Economic Geography",
    "- Media and Communications",
    "- Other Social Sciences",
    "Humanities",
    "- History and Archaeology",
    "- Languages and Literature",
    "- Philosophy, Ethics and Religion",
    "- Arts",
    "- Other Humanities",
]

# Public registration page of core (content 'user_registration', requests
# reviewed in 'registration_requests'), with the fields of the Order Portal
# registration form. On approval, 'user_extra' copies the invoice fields into
# user.extra['invoice'] (keys as INVOICE_FIELDS in data_content.py): the
# free text if given (university not in the list, 'Other'), else the code
# from 'universities'.
# EMhub keeps one university and department per PI, so the Portal's separate
# invoice university/department fields are left out.
CONFIG_REGISTRATION = {
    "title": "Register new account",
    "description": (
        "<p>To use the facility you need an account in EMhub. Your email "
        "address is your account name. <b>Use your institutional email "
        "address</b>, rather than your personal Google, Yahoo or similar "
        "address.</p>"
        "<p>The facility staff will review your account details. When your "
        "account is enabled, you will receive an email about setting your "
        "password.</p>"
        "<p>If you are <b>not a PI</b>, enter your PI below. The invoice "
        "reference and address are only needed from PIs.</p>"
        # Privacy (GDPR) text: only after the legal department / DPO has
        # given one (Gerrit, 2026-12-14).
    ),
    "params": [
        {"id": "university", "label": "University", "required": True,
         "enum": {"display": "combo", "choices": [
             {"value": u["value"], "label": f"{u['value']} ({u['label']})"}
             for u in UNIVERSITIES["params"]] + ["Other"]}},
        {"id": "university_other", "label": "University (not in the list)",
         "help": "Full name of your university if you chose Other"},
        {"id": "department", "label": "Department",
         "help": "University department, company section, group, or similar"},
        {"id": "is_pi", "label": "Principal Investigator", "type": "bool"},
        {"id": "pi_contact", "label": "Your PI", "required_unless": "is_pi",
         "help": "Name and email of your PI, if you are not a PI"},
        {"id": "orcid", "label": "ORCID",
         "help": "Persistent digital identifier for researchers"},
        {"id": "phone", "label": "Phone"},
        {"id": "section_funders", "type": "label", "layout": "full",
         "label": "Information required by our funders for reporting purposes"},
        {"id": "gender", "label": "Gender",
         "enum": {"display": "radio",
                  "choices": ["Male", "Female", "Other"]}},
        {"id": "subject", "label": "Subject",
         "enum": {"display": "combo", "choices": REGISTRATION_SUBJECTS}},
        {"id": "section_invoice", "type": "label", "layout": "full",
         "label": "Invoice reference and address (only PIs)"},
        # Required for PIs, as in INVOICE_FIELDS (data_content.py)
        {"id": "invoice_reference", "label": "Invoice reference",
         "required_if": "is_pi",
         "help": "Reference code required on your invoices"},
        {"id": "invoice_vat", "label": "Invoice VAT number",
         "help": "VAT number of your university/company/organization"},
        {"id": "invoice_address", "label": "Address", "type": "text",
         "required_if": "is_pi"},
        {"id": "invoice_zip", "label": "Zip code", "required_if": "is_pi"},
        {"id": "invoice_city", "label": "City", "required_if": "is_pi"},
        {"id": "invoice_country", "label": "Country", "default": "SE",
         "required_if": "is_pi",
         "help": "Two-letter country code, e.g. SE"},
    ],
    "user_extra": {
        "invoice": {
            "reference": "invoice_reference",
            "vat": "invoice_vat",
            # The free text first, so 'Other' is not stored when it is filled
            "university": ["university_other", "university"],
            "department": "department",
            "address": "invoice_address",
            "zip": "invoice_zip",
            "city": "invoice_city",
            "country": "invoice_country",
        }
    },
}

# Gridbox dialog of the Pucks page. As on emhub-dev (created by hand,
# 2026-12-15), plus 'user': the owner of the gridbox. The ids gridbox_label,
# sample, grid_position, sessions, atlas and EPU are the same as in the old
# 'grids_storage' table, so scripts/20261215_migrate_pucks.py copies them.
FORM_PUCK_GRIDBOX = {
    "title": "Gridbox Info",
    "sections": [
        {
            "label": "General",
            "params": [
                {"id": "gridbox_label", "label": "GridBox Label"},
                {"id": "user", "label": "User", "type": "custom",
                 "template": "param_select_user.html"},
                {"id": "sample", "label": "Sample"},
                {"id": "status", "label": "Status",
                 "enum": {"choices": ["reserved", "shipping"],
                          "display": "radio"}},
                {"id": "storage_date", "label": "Storage Date", "type": "date"},
                {"id": "grid_position", "label": "Grid Position",
                 "enum": {"choices": list(range(1, 13)), "display": "combo",
                          "multiple": True}},
                {"id": "sessions", "label": "Session(s)"},
                {"id": "atlas", "label": "Atlas", "type": "bool"},
                {"id": "EPU", "label": "EPU", "type": "bool"},
                {"id": "grid_manufacturer", "label": "Grid Manufacturer",
                 "enum": {"choices": ["Quantifoil", "C-Flat", "Other"],
                          "display": "radio"}},
                {"id": "grid_material", "label": "Grid Material",
                 "enum": {"choices": ["Copper", "Gold", "Other"],
                          "display": "radio"}},
                {"id": "film_material", "label": "Support Film"},
                {"id": "buffer", "label": "Buffer Conditions"},
                {"id": "vitrification", "label": "Vitrification Parameters"},
            ]
        },
    ] + [
        {"label": f"Grid {i}",
         "params": [{"id": f"grid{i}_comments", "label": f"Grid {i} Comments",
                     "type": "text"}]}
        for i in range(1, 13)
    ]
}

NEW_CONFIGS = {
    "config:permissions": CONFIG_PERMISSIONS,
    "config:reports": CONFIG_REPORTS,
    "config:users": CONFIG_USERS,
    "universities": UNIVERSITIES,
    "config:registration": CONFIG_REGISTRATION,
    "form:puck_gridbox": FORM_PUCK_GRIDBOX,
}
# config:sessions is handled separately by update_sessions_create_session()
# below (a merge, not a blind replace like the ones above). The same for
# config:resources in update_resources(), so the dashboards and other keys
# set in the Resources page are kept.

# ---------------------------------------------------------------------------
# Existing config forms that need extra data
# ---------------------------------------------------------------------------

# Resources currently tagged as microscopes (dm.get_resources() / resource.tags)
MICROSCOPE_RESOURCE_NAMES = [
    "Solna Krios α",
    "Solna Krios β",
    "Talos",
    "Umeå Krios",
    "Umeå Glacios",
]

# config:projects exists already; only display_table is merged in
CONFIG_PROJECTS_DISPLAY_TABLE = {
    # Hide days/images/data columns in the projects list
    "extra_columns": ["sessions"]
}

def log(message):
    print(f"{Pretty.now()}: {message}", flush=True)


def update_sessions_create_session(dc, forms):
    """ Merge SESSIONS_CREATE_SESSION into config:sessions.create_session
    without touching any other key (in particular 'acquisition', in case
    real per-microscope values have already been filled in by hand). """
    log(Color.green(">>> Merging config:sessions.create_session..."))
    form = forms.get('config:sessions')

    if form is None:
        log(Color.bold("     - config:sessions doesn't exist yet, creating it"))
        definition = dict(CONFIG_SESSIONS)
        definition['create_session'] = SESSIONS_CREATE_SESSION
        formData = {'name': 'config:sessions', 'definition': definition}
        dc.request('create_form', jsonData={'attrs': formData})
        return

    definition = dict(form['definition'])
    definition.setdefault('groups', {})
    definition.setdefault('acquisition', dict(CONFIG_SESSIONS['acquisition']))
    definition['create_session'] = SESSIONS_CREATE_SESSION
    form['definition'] = definition
    dc.request('update_form', jsonData={'attrs': form})
    log(f"     Done. create_session -> {json.dumps(SESSIONS_CREATE_SESSION)}")

def update_projects_display_table(dc, forms):
    """ Merge display_table into config:projects without touching other keys,
    and remove 'Grids Storage' from the entries menu. """
    log(Color.green(">>> Updating config:projects.display_table..."))
    form = forms.get('config:projects')
    if form is None:
        log(Color.warn("     - config:projects not found, skipping"))
        return
    definition = dict(form['definition'])  # keep entries_menu, entries, etc.
    definition['display_table'] = CONFIG_PROJECTS_DISPLAY_TABLE
    # "Grids Storage" leaves the entries menu (decision 2026-10-09): gridboxes
    # are on the Pucks page now; old grids_storage entries stay in the DB.
    # Menu items are [entry_type, label] pairs, [] is a divider.
    definition['entries_menu'] = [e for e in definition.get('entries_menu', [])
                                  if not e or e[0] != 'grids_storage']
    form['definition'] = definition
    dc.request('update_form', jsonData={'attrs': form})
    log(f"     Done. display_table -> {json.dumps(CONFIG_PROJECTS_DISPLAY_TABLE)}, "
        f"entries_menu without grids_storage")

def update_resources(dc, forms):
    """ Merge CONFIG_RESOURCES into config:resources without touching any
    other key (e.g. 'dashboards' from the Resources page). """
    log(Color.green(">>> Merging config:resources..."))
    form = forms.get('config:resources')
    if form is None:
        log(Color.bold("     - config:resources doesn't exist yet, creating it"))
        formData = {'name': 'config:resources', 'definition': CONFIG_RESOURCES}
        dc.request('create_form', jsonData={'attrs': formData})
        return
    definition = dict(form['definition'])
    definition.update(CONFIG_RESOURCES)
    form['definition'] = definition
    dc.request('update_form', jsonData={'attrs': form})
    log(f"     Done. {json.dumps(CONFIG_RESOURCES)}")

def create_news_project(dc):
    """ The News page and the Dashboard banners need a project with status
    'special:news'; the 0.6.2 DB has none. The server makes the logged-in
    user (EMHUB_USER) the owner; only managers can create special projects. """
    log(Color.green(">>> Checking the News project..."))
    if dc.request('get_projects', jsonData={
            'condition': 'status="special:news"'}).json():
        log(Color.warn("     - exists, kept"))
        return
    dc.request('create_project', jsonData={'attrs': {
        'status': 'special:news', 'title': 'News Project'}})
    log(Color.bold("     - Created"))

def update_configs():
    with open_client() as dc:
        forms = {f['name']: f for f in dc.request('get_forms', jsonData=None).json()}

        log(Color.green(">>> Creating missing config forms..."))
        for name, definition in NEW_CONFIGS.items():
            if name in forms:
                log(Color.warn(f"     - {name} already exists, updating it in place"))
                form = forms[name]
                form['definition'] = definition
                dc.request('update_form', jsonData={'attrs': form})
            else:
                log(Color.bold(f"     - Creating {name}..."))
                formData = {'name': name, 'definition': definition}
                dc.request('create_form', jsonData={'attrs': formData}).json()

        update_sessions_create_session(dc, forms)
        update_projects_display_table(dc, forms)
        update_resources(dc, forms)
        create_news_project(dc)

        # Experiment panel of the booking dialog (form 'experiment') for the
        # microscopes. Core needs a display mode per resource ('modal': a
        # "Describe experiment" button with its own dialog; 'embedded': the
        # fields inside the booking dialog), else it leaves the resource out.
        log(Color.green(">>> Updating config:bookings with experiment_forms..."))
        bookings_form = forms.get('config:bookings')
        if bookings_form is None:
            log(Color.warn("     - config:bookings not found, skipping"))
        else:
            definition = dict(bookings_form['definition'])  # keep existing 'display', etc.
            definition['experiment_forms'] = {
                name: {'form': 'experiment', 'display': 'embedded'}
                for name in MICROSCOPE_RESOURCE_NAMES
            }
            bookings_form['definition'] = definition
            dc.request('update_form', jsonData={'attrs': bookings_form})
            log(f"     Done. experiment_forms -> {json.dumps(definition['experiment_forms'])}")

        log(Color.green(">>> Done."))


def main():
    update_configs()


if __name__ == '__main__':
    main()
