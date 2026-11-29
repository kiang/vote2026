#!/usr/bin/env python3
"""Generate per-cunli election result data from XLS/XLSX vote count files.

Reads raw vote count files from raw/全國投開票所一覽表/計票/ and 公投/,
aggregates polling-station-level results into per-village (cunli) totals,
and merges them into the existing per-cunli JSON files in docs/candidates/.
"""

import glob
import json
import os
import re

import xlrd

VOTE2026_DIR = os.path.dirname(os.path.abspath(__file__))
RAW_DIR = os.path.join(VOTE2026_DIR, 'raw', '全國投開票所一覽表')
COUNTING_DIR = os.path.join(RAW_DIR, '計票')
REFERENDUM_DIR = os.path.join(RAW_DIR, '公投')
OUTPUT_DIR = os.path.join(VOTE2026_DIR, 'docs', 'candidates')
GEOJSON_DIR = '/home/kiang/public_html/db.cec.gov.tw/data/elections/2026'


def parse_int(s):
    """Parse a string that may have commas into an int, return 0 for empty/non-numeric."""
    if not s:
        return 0
    s = str(s).replace(',', '').strip()
    if not s:
        return 0
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return 0


def find_summary_col(ws, header_row=1):
    """Find the column index of 有效票數 (valid votes) in the header row."""
    for c in range(ws.ncols):
        val = str(ws.cell_value(header_row, c))
        if '有效票數' in val:
            return c
    return None


def parse_candidate_header(cell_value):
    """Parse a candidate header cell like '1\\n郭璽\\n台灣麻將最大黨' into (number, name, party)."""
    parts = str(cell_value).strip().split('\n')
    if len(parts) >= 3:
        return {'number': parts[0].strip(), 'name': parts[1].strip(), 'party': parts[2].strip()}
    elif len(parts) == 2:
        return {'number': parts[0].strip(), 'name': parts[1].strip(), 'party': ''}
    return None


def build_villcode_map():
    """Build mapping from (countyName, townName, villName) -> villcode using GeoJSON."""
    villcode_map = {}
    town_code_map = {}
    for path in glob.glob(os.path.join(GEOJSON_DIR, '*.json')):
        fname = os.path.basename(path)
        if fname == 'list.csv' or not fname.endswith('.json'):
            continue
        with open(path, 'r', encoding='utf-8') as f:
            fc = json.load(f)
        for feat in fc['features']:
            p = feat['properties']
            cn = p.get('COUNTYNAME', '')
            tn = p.get('TOWNNAME', '')
            vn = p.get('VILLNAME', '')
            vc = p.get('VILLCODE', '')
            tc = p.get('TOWNCODE', '')
            if cn and tn and vn and vc:
                villcode_map[(cn, tn, vn)] = vc
            if cn and tn and tc:
                town_code_map[(cn, tn)] = tc
    return villcode_map, town_code_map


def detect_file_type(filename):
    """Detect election type from filename pattern."""
    if '縣市長' in filename or '市長' in filename and '鄉' not in filename and '原住民區' not in filename:
        return 'mayor'
    if '縣市議員' in filename or '議員' in filename:
        return 'council'
    if '鄉(鎮、市)長' in filename or '鄉鎮市長' in filename:
        return 'town_mayor'
    if '原住民區長' in filename:
        return 'indigenous_mayor'
    if '鄉(鎮、市)民代表' in filename or '鄉鎮市民代表' in filename:
        return 'town_rep'
    if '原住民區民代表' in filename:
        return 'indigenous_rep'
    if '村(里)長' in filename or '村里長' in filename:
        return 'village_chief'
    return None


def parse_mayor_xls(filepath, county_name):
    """Parse mayor/county-head XLS. Returns {(county, town, vill): {candidates, summary}} per village."""
    results = {}
    wb = xlrd.open_workbook(filepath)
    ws = wb.sheet_by_index(0)

    candidates = []
    candidate_cols = []
    header_row = 2
    for c in range(3, ws.ncols):
        val = ws.cell_value(header_row, c)
        cand = parse_candidate_header(val)
        if cand:
            candidates.append(cand)
            candidate_cols.append(c)
        else:
            break

    summary_start = find_summary_col(ws)
    if summary_start is None:
        return results, candidates

    for r in range(5, ws.nrows):
        col0 = str(ws.cell_value(r, 0)).strip()
        col1 = str(ws.cell_value(r, 1)).strip()
        col2 = str(ws.cell_value(r, 2)).strip()

        if col0 and not col1:
            continue
        if not col1 or not col2:
            continue

        vill_name = col1

        town_name = ''
        for rr in range(r, -1, -1):
            v = str(ws.cell_value(rr, 0)).strip()
            if v:
                town_name = v
                break

        votes = []
        for c in candidate_cols:
            votes.append(parse_int(ws.cell_value(r, c)))

        valid_votes = parse_int(ws.cell_value(r, summary_start))
        invalid_votes = parse_int(ws.cell_value(r, summary_start + 1))
        total_votes = parse_int(ws.cell_value(r, summary_start + 2))
        voter_count = parse_int(ws.cell_value(r, summary_start + 6))

        key = (county_name, town_name, vill_name)
        if key not in results:
            results[key] = {
                'candidates': [dict(c) for c in candidates],
                'votes': [0] * len(candidates),
                'valid_votes': 0,
                'invalid_votes': 0,
                'total_votes': 0,
                'voter_count': 0,
            }
        for i, v in enumerate(votes):
            results[key]['votes'][i] += v
        results[key]['valid_votes'] += valid_votes
        results[key]['invalid_votes'] += invalid_votes
        results[key]['total_votes'] += total_votes
        results[key]['voter_count'] += voter_count

    return results, candidates


def parse_standard_xls(filepath, county_name, file_type):
    """Parse council/town_mayor/town_rep/indigenous XLS files.

    For council: each sheet is a district.
    For town_mayor: single sheet, district changes by col0.
    For town_rep/indigenous_rep: each sheet is a town, district changes by col0.
    """
    results = {}
    wb = xlrd.open_workbook(filepath)

    for si in range(wb.nsheets):
        ws = wb.sheet_by_index(si)
        sheet_name = wb.sheet_names()[si]

        candidates = []
        candidate_cols = []
        header_row = 2
        for c in range(3, ws.ncols):
            val = ws.cell_value(header_row, c)
            cand = parse_candidate_header(val)
            if cand:
                candidates.append(cand)
                candidate_cols.append(c)
            else:
                break

        if not candidates:
            continue

        summary_start_col = find_summary_col(ws)
        if summary_start_col is None:
            continue

        current_district = ''
        current_town = ''

        for r in range(5, ws.nrows):
            col0 = str(ws.cell_value(r, 0)).strip()
            col1 = str(ws.cell_value(r, 1)).strip()
            col2 = str(ws.cell_value(r, 2)).strip()

            if col0 and not col1:
                if file_type in ('town_mayor', 'indigenous_mayor'):
                    current_town = col0
                elif file_type in ('town_rep', 'indigenous_rep'):
                    current_district = col0
                else:
                    current_district = col0
                continue

            if not col1 or not col2:
                continue

            vill_name = col1
            town_name = ''

            if file_type == 'council':
                for rr in range(r, -1, -1):
                    v = str(ws.cell_value(rr, 0)).strip()
                    if v:
                        town_name = v
                        break
            elif file_type in ('town_mayor', 'indigenous_mayor'):
                town_name = current_town
            elif file_type in ('town_rep', 'indigenous_rep'):
                town_name = sheet_name
                for rr in range(r, -1, -1):
                    v = str(ws.cell_value(rr, 0)).strip()
                    if v:
                        break

            if not town_name:
                for rr in range(r, -1, -1):
                    v = str(ws.cell_value(rr, 0)).strip()
                    if v:
                        town_name = v
                        break

            votes = []
            for c in candidate_cols:
                votes.append(parse_int(ws.cell_value(r, c)))

            sc = summary_start_col
            valid_votes = parse_int(ws.cell_value(r, sc))
            invalid_votes = parse_int(ws.cell_value(r, sc + 1))
            total_votes = parse_int(ws.cell_value(r, sc + 2))

            district_label = ''
            if file_type == 'council':
                district_label = sheet_name
            elif file_type in ('town_rep', 'indigenous_rep'):
                district_label = current_district if current_district else sheet_name

            key = (county_name, town_name, vill_name)
            result_key = (key, district_label)

            if result_key not in results:
                results[result_key] = {
                    'candidates': [dict(c) for c in candidates],
                    'votes': [0] * len(candidates),
                    'valid_votes': 0,
                    'invalid_votes': 0,
                    'total_votes': 0,
                }
                if district_label:
                    results[result_key]['district'] = district_label

            for i, v in enumerate(votes):
                results[result_key]['votes'][i] += v
            results[result_key]['valid_votes'] += valid_votes
            results[result_key]['invalid_votes'] += invalid_votes
            results[result_key]['total_votes'] += total_votes

    flat = {}
    for (key, district_label), data in results.items():
        flat.setdefault(key, []).append(data)
    return flat


def parse_village_chief_xls(filepath, county_name):
    """Parse village chief XLS. Each sheet is a district (town), villages cycle within."""
    results = {}
    wb = xlrd.open_workbook(filepath)

    for si in range(wb.nsheets):
        ws = wb.sheet_by_index(si)
        town_name = wb.sheet_names()[si]

        current_vill = ''
        candidates = []
        candidate_cols = []

        header_row = 2
        for c in range(2, ws.ncols):
            val = ws.cell_value(header_row, c)
            cand = parse_candidate_header(val)
            if cand:
                candidates.append(cand)
                candidate_cols.append(c)
            else:
                break

        if not candidates:
            continue

        summary_start_col = find_summary_col(ws)
        if summary_start_col is None:
            continue
        current_candidates = list(candidates)
        current_candidate_cols = list(candidate_cols)

        r = 5
        while r < ws.nrows:
            col0 = str(ws.cell_value(r, 0)).strip()
            col1 = str(ws.cell_value(r, 1)).strip()

            if col0:
                current_vill = col0
                r += 1
                continue

            if not col1:
                val_at_2 = ws.cell_value(r, 2) if ws.ncols > 2 else ''
                if val_at_2 and '\n' in str(val_at_2):
                    new_candidates = []
                    new_candidate_cols = []
                    for c in range(2, ws.ncols):
                        val = ws.cell_value(r, c)
                        cand = parse_candidate_header(val)
                        if cand:
                            new_candidates.append(cand)
                            new_candidate_cols.append(c)
                        else:
                            break
                    if new_candidates:
                        current_candidates = new_candidates
                        current_candidate_cols = new_candidate_cols
                r += 1
                continue

            station = col1
            vill_name = current_vill

            if not vill_name:
                r += 1
                continue

            votes = []
            for c in current_candidate_cols:
                votes.append(parse_int(ws.cell_value(r, c)))

            sc = summary_start_col
            valid_votes = parse_int(ws.cell_value(r, sc))
            invalid_votes = parse_int(ws.cell_value(r, sc + 1))
            total_votes = parse_int(ws.cell_value(r, sc + 2))

            key = (county_name, town_name, vill_name)
            if key not in results:
                results[key] = {
                    'candidates': [dict(c) for c in current_candidates],
                    'votes': [0] * len(current_candidates),
                    'valid_votes': 0,
                    'invalid_votes': 0,
                    'total_votes': 0,
                }
            for i, v in enumerate(votes):
                if i < len(results[key]['votes']):
                    results[key]['votes'][i] += v
            results[key]['valid_votes'] += valid_votes
            results[key]['invalid_votes'] += invalid_votes
            results[key]['total_votes'] += total_votes

            r += 1

    return results


def parse_referendum_xlsx(filepath):
    """Parse referendum XLSX. Returns {(county, town, vill): {agree, disagree, ...}}."""
    try:
        import openpyxl
    except ImportError:
        print("WARNING: openpyxl not installed, skipping referendum files")
        return {}

    results = {}
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows = list(ws.iter_rows(values_only=True))

        if len(rows) < 7:
            continue

        case_name = sheet_name

        current_town = ''
        for r_idx in range(6, len(rows)):
            row = rows[r_idx]
            if not row or len(row) < 8:
                continue

            col0 = str(row[0] or '').strip()
            col1 = str(row[1] or '').strip()
            col2 = str(row[2] or '').strip()

            if col0 and '總' in col0 and '計' in col0:
                continue

            if col0 and not col1:
                current_town = col0.replace('　', '').strip()
                continue

            if not col1 or not col2:
                continue

            vill_name = col1
            town_name = current_town

            agree = parse_int(row[3]) if len(row) > 3 else 0
            disagree = parse_int(row[4]) if len(row) > 4 else 0
            valid_votes = parse_int(row[5]) if len(row) > 5 else 0
            invalid_votes = parse_int(row[6]) if len(row) > 6 else 0
            total_votes = parse_int(row[7]) if len(row) > 7 else 0

            key = (town_name, vill_name)
            if key not in results:
                results[key] = {
                    'case': case_name,
                    'agree': 0,
                    'disagree': 0,
                    'valid_votes': 0,
                    'invalid_votes': 0,
                    'total_votes': 0,
                }
            results[key]['agree'] += agree
            results[key]['disagree'] += disagree
            results[key]['valid_votes'] += valid_votes
            results[key]['invalid_votes'] += invalid_votes
            results[key]['total_votes'] += total_votes

    wb.close()
    return results


def format_result(data):
    """Format aggregated result into output structure."""
    result = {}
    cands = data.get('candidates', [])
    votes = data.get('votes', [])
    result['candidates'] = []
    for i, c in enumerate(cands):
        entry = {
            'number': c['number'],
            'name': c['name'],
            'party': c['party'],
            'votes': votes[i] if i < len(votes) else 0,
        }
        result['candidates'].append(entry)
    result['valid_votes'] = data['valid_votes']
    result['invalid_votes'] = data['invalid_votes']
    result['total_votes'] = data['total_votes']
    if 'district' in data:
        result['district'] = data['district']
    return result


def election_type_label(file_type, filename):
    """Map file_type to the election label used in output."""
    if file_type == 'mayor':
        if '直轄市' in filename or '市長' in filename:
            return '縣市長'
        return '縣市長'
    if file_type == 'council':
        return '縣市議員'
    if file_type == 'town_mayor':
        return '鄉鎮市長'
    if file_type == 'indigenous_mayor':
        return '山地原住民區長'
    if file_type == 'town_rep':
        return '鄉鎮市民代表'
    if file_type == 'indigenous_rep':
        return '山地原住民區民代表'
    if file_type == 'village_chief':
        return '村里長'
    return file_type


def generate():
    print("Building villcode map from GeoJSON...")
    villcode_map, town_code_map = build_villcode_map()

    all_results = {}

    print("Processing vote count XLS files...")
    for county_dir in sorted(glob.glob(os.path.join(COUNTING_DIR, '*'))):
        if not os.path.isdir(county_dir):
            continue
        county_dirname = os.path.basename(county_dir)
        m = re.match(r'(\d+)(.*)', county_dirname)
        if not m:
            continue
        county_code = m.group(1)
        county_name = m.group(2)
        print(f"  {county_name}...")

        for xls_path in sorted(glob.glob(os.path.join(county_dir, '*.xls'))):
            filename = os.path.basename(xls_path)
            file_type = detect_file_type(filename)
            if not file_type:
                print(f"    WARNING: unknown file type for {filename}")
                continue

            label = election_type_label(file_type, filename)

            try:
                if file_type == 'mayor':
                    parsed, _ = parse_mayor_xls(xls_path, county_name)
                    for key, data in parsed.items():
                        cn, tn, vn = key
                        vc = villcode_map.get((cn, tn, vn))
                        if not vc:
                            continue
                        all_results.setdefault(vc, {})
                        all_results[vc][label] = format_result(data)

                elif file_type == 'village_chief':
                    parsed = parse_village_chief_xls(xls_path, county_name)
                    for key, data in parsed.items():
                        cn, tn, vn = key
                        vc = villcode_map.get((cn, tn, vn))
                        if not vc:
                            continue
                        all_results.setdefault(vc, {})
                        all_results[vc][label] = format_result(data)

                elif file_type in ('council', 'town_rep', 'indigenous_rep'):
                    parsed = parse_standard_xls(xls_path, county_name, file_type)
                    for key, data_list in parsed.items():
                        cn, tn, vn = key
                        vc = villcode_map.get((cn, tn, vn))
                        if not vc:
                            continue
                        all_results.setdefault(vc, {})
                        for data in data_list:
                            result = format_result(data)
                            if label not in all_results[vc]:
                                all_results[vc][label] = result
                            else:
                                existing = all_results[vc][label]
                                if isinstance(existing, list):
                                    existing.append(result)
                                else:
                                    all_results[vc][label] = [existing, result]

                elif file_type in ('town_mayor', 'indigenous_mayor'):
                    parsed = parse_standard_xls(xls_path, county_name, file_type)
                    for key, data_list in parsed.items():
                        cn, tn, vn = key
                        vc = villcode_map.get((cn, tn, vn))
                        if not vc:
                            continue
                        all_results.setdefault(vc, {})
                        for data in data_list:
                            all_results[vc][label] = format_result(data)

            except Exception as e:
                print(f"    ERROR processing {filename}: {e}")

    print("Processing referendum XLSX files...")
    for ref_dir in sorted(glob.glob(os.path.join(REFERENDUM_DIR, '*'))):
        if not os.path.isdir(ref_dir):
            continue
        ref_dirname = os.path.basename(ref_dir)
        m = re.match(r'公投-(.*)', ref_dirname)
        if not m:
            continue
        county_name = m.group(1)
        print(f"  公投 - {county_name}...")

        for xlsx_path in sorted(glob.glob(os.path.join(ref_dir, '*.xlsx'))):
            try:
                parsed = parse_referendum_xlsx(xlsx_path)
                for (tn, vn), data in parsed.items():
                    vc = villcode_map.get((county_name, tn, vn))
                    if not vc:
                        continue
                    all_results.setdefault(vc, {})
                    ref_label = f"公投{data['case']}"
                    all_results[vc][ref_label] = {
                        'agree': data['agree'],
                        'disagree': data['disagree'],
                        'valid_votes': data['valid_votes'],
                        'invalid_votes': data['invalid_votes'],
                        'total_votes': data['total_votes'],
                    }
            except Exception as e:
                print(f"    ERROR processing {os.path.basename(xlsx_path)}: {e}")

    print(f"Merging results into {len(all_results)} cunli JSON files...")
    updated = 0
    created = 0
    for vc, results in sorted(all_results.items()):
        out_path = os.path.join(OUTPUT_DIR, f'{vc}.json')
        if os.path.exists(out_path):
            with open(out_path, 'r', encoding='utf-8') as f:
                existing = json.load(f)
            updated += 1
        else:
            existing = {
                'villcode': vc,
            }
            created += 1

        existing['results'] = results

        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, 'w', encoding='utf-8') as f:
            json.dump(existing, f, ensure_ascii=False, separators=(',', ':'))

    print(f"Done. Updated {updated} existing files, created {created} new files.")


if __name__ == '__main__':
    generate()
