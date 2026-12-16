#!/usr/bin/env python
# **************************************************************************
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
# **************************************************************************

"""
Carry the puck data of EMhub 0.6.2 over to the Pucks page of EMhub 2.0.

Decisions (Head of Unit, 2026-12-15, see projects/emhub-migration/notes.md):
- Pucks whose label starts with OLD_PUCK are deleted, not carried over.
- The locations (dewar, cane, position) stay as they are: 0.6.2 and 2.0 use
  the same columns. Every (dewar, cane) pair of the kept pucks must exist in
  config:dewars, else the Pucks page fails; the script stops before writing
  anything if one is missing.
- The old 'extra' of the kept pucks is replaced (0.6.2 left it as
  double-encoded JSON), then the gridboxes are written.
- Contents: each row of the old 'grids_storage' entries (one gridbox:
  puck_id, box_position, ...) becomes a gridbox of the puck at box_position.
  If several rows use the same puck and box position, the newest entry wins
  (entry date, then entry id, then the later row); the others are listed.
  The SLL form:puck_gridbox has the same field ids as the old table
  (gridbox_label, sample, grid_position, sessions, atlas, EPU), so the
  values are copied as they are. storage_date = date of the entry, as
  YYYY/MM/DD like the gridbox dialog saves it. sample falls back to
  gridbox_label (the server requires a sample).
  Rows without a kept puck, a box position or any text are skipped and listed.
- Owner: the gridbox field 'user' gets the owner of the old entry's project.
- No lab access is set on the pucks (done later, by hand).
- The old 'grids_storage' entries stay in the DB.

Without --apply the script only prints what it would do.

Run it with the usual SLL client env vars (EMHUB_SERVER_URL, EMHUB_USER,
EMHUB_PASSWORD) of a manager account:

    python scripts/20261215_migrate_pucks.py            # dry run
    python scripts/20261215_migrate_pucks.py --apply    # write
"""

import argparse

from emtools.utils import Pretty, Color
from emhub.client import open_client

OLD_PREFIX = 'OLD_PUCK'
BOX_POSITIONS = range(1, 13)
# Fields of the old grids_storage rows with the same id in form:puck_gridbox
GRIDBOX_FIELDS = ['gridbox_label', 'sample', 'grid_position', 'sessions',
                  'atlas', 'EPU']


def log(message):
    print(f"{Pretty.now()}: {message}", flush=True)


def request(dc, method, attrs):
    """ Send a request and stop on an error answer: the server sends errors
    as {'error': ...} with HTTP 200, so raise_for_status() does not catch them. """
    result = dc.request(method, jsonData={'attrs': attrs}).json()
    if 'error' in result:
        raise Exception(f"{method} {attrs.get('id', '')}: {result['error']}")
    return result


def missing_locations(pucks, dewars_config):
    """ (dewar, cane) pairs of the pucks that config:dewars does not have. """
    known = {(d['id'], c['id'])
             for d in dewars_config.get('dewars', [])
             for c in d.get('canes', [])}
    return sorted({(p['dewar'], p['cane']) for p in pucks} - known)


def gridbox_from_row(row, date):
    """ The gridbox of an old row: the fields with a value, the storage date
    and a sample (the label if the row has none). None if it has neither. """
    gridbox = {k: row[k].strip() if isinstance(row[k], str) else row[k]
               for k in GRIDBOX_FIELDS if row.get(k) not in (None, '', [])}
    gridbox['sample'] = gridbox.get('sample') or gridbox.get('gridbox_label')
    if not gridbox['sample']:
        return None
    gridbox['storage_date'] = date[:10].replace('-', '/')
    return gridbox


def collect_gridboxes(entries, puck_ids, owners):
    """ Gridboxes per puck id and box position from the grids_storage rows;
    'owners' maps project id -> owner user id. Returns (gridboxes, replaced,
    skipped). """
    gridboxes = {}  # puck_id -> {position: (sort key, gridbox)}
    replaced, skipped = [], []

    for e in sorted(entries, key=lambda e: (e['date'], e['id'])):
        rows = (e.get('extra') or {}).get('data', {}).get('grids_storage_table', [])
        for i, row in enumerate(rows):
            where = f"entry {e['id']} row {i + 1}"
            try:
                puck_id = int(row.get('puck_id'))
                position = int(row.get('box_position'))
            except (TypeError, ValueError):
                skipped.append(f"{where}: no puck or box position")
                continue
            if puck_id not in puck_ids:
                skipped.append(f"{where}: puck {puck_id} is not carried over")
                continue
            if position not in BOX_POSITIONS:
                skipped.append(f"{where}: box position {position}")
                continue
            gridbox = gridbox_from_row(row, e['date'])
            if gridbox is None:
                skipped.append(f"{where}: no label and no sample")
                continue
            if owner_id := owners.get(e['project_id']):
                gridbox['user'] = owner_id

            boxes = gridboxes.setdefault(puck_id, {})
            if position in boxes:
                replaced.append(f"puck {puck_id} box {position}: "
                                f"'{boxes[position]['sample']}' replaced by {where}")
            boxes[position] = gridbox

    return gridboxes, replaced, skipped


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply', action='store_true',
                   help="Write the changes; without it, only print them.")
    args = p.parse_args()

    with open_client() as dc:
        pucks = dc.request('get_pucks', jsonData=None).json()
        old = [p for p in pucks if p['label'].startswith(OLD_PREFIX)]
        keep = [p for p in pucks if not p['label'].startswith(OLD_PREFIX)]
        log(f"Pucks: {len(pucks)}, {OLD_PREFIX}*: {len(old)}, carried over: {len(keep)}")

        forms = {f['name']: f for f in dc.request('get_forms', jsonData=None).json()}
        dewars_config = forms.get('config:dewars', {}).get('definition', {})
        if missing := missing_locations(keep, dewars_config):
            log(Color.red("Missing in config:dewars (dewar, cane): "
                          + ", ".join(str(m) for m in missing)))
            log(Color.red("Nothing written. Add them to config:dewars first."))
            return

        entries = dc.request('get_entries', jsonData={
            'condition': "type='grids_storage'"}).json()
        owners = {pr['id']: pr['user_id']
                  for pr in dc.request('get_projects', jsonData=None).json()}
        gridboxes, replaced, skipped = collect_gridboxes(
            entries, {p['id'] for p in keep}, owners)
        log(f"grids_storage entries: {len(entries)}, pucks with gridboxes: "
            f"{len(gridboxes)}, gridboxes: {sum(len(b) for b in gridboxes.values())}")

        for title, lines in [("Replaced by a newer row", replaced),
                             ("Skipped rows", skipped)]:
            log(Color.warn(f">>> {title}: {len(lines)}"))
            for line in lines:
                log(f"     - {line}")

        log(Color.green(">>> Gridboxes per puck"))
        for p in sorted(keep, key=lambda p: p['id']):
            for position, gb in sorted(gridboxes.get(p['id'], {}).items()):
                log(f"     - {p['label']} (id {p['id']}) box {position}: {gb}")

        if not args.apply:
            log(Color.bold("Dry run: nothing written. Run with --apply to write."))
            return

        log(Color.green(f">>> Deleting {len(old)} {OLD_PREFIX}* pucks..."))
        for p in old:
            request(dc, 'delete_puck', {'id': p['id']})

        log(Color.green(f">>> Writing {len(keep)} pucks..."))
        for p in keep:
            request(dc, 'update_puck', {'id': p['id'], 'extra': {},
                                        'extra_replace': True})
            if boxes := gridboxes.get(p['id']):
                request(dc, 'update_puck', {'id': p['id'], 'extra': {
                    'gridboxes': {str(pos): gb for pos, gb in boxes.items()}}})

        log(Color.green(">>> Done."))


if __name__ == '__main__':
    main()
