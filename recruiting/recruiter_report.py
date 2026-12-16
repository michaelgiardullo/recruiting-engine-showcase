"""Portable, offline review of stored job evidence. Never rescore or contact a site."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import escape
from io import BytesIO
from tempfile import SpooledTemporaryFile
from zipfile import ZipFile, ZIP_DEFLATED

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import store, connections
from .sourcing import source_state, decorate_record
from .role_dates import role_dates
from .public_evidence import canonical_profile_url


STATUS = {'strong':'Strong', 'partial':'Partial', 'not_stated':'Not stated',
          'contradicted':'Contradicted', 'stated':'Stated', 'inferred':'Text only'}


def records_with_sources(jid, job):
    # The same canonical URL may have been found publicly and be on a team list.
    records = store.candidates(jid)
    state = source_state(job, records)
    with store.connect() as db:
        team = {r[0] for r in db.execute('SELECT DISTINCT profile_url FROM connections')}
    result = []
    for record in store.unique_reviews(jid, records):
        item = decorate_record(record, state)
        url = connections.profile_link(item['candidate'].get('profile_url') or '')
        origin = item.get('acquired_via') or (item.get('retrieval') or {}).get('source')
        public = origin == 'public' or 'public' in item['source_memberships']
        connected = origin == 'connection' or url in team
        label = 'Connection + Public' if connected and public else (
            'Public' if public else 'Connection' if connected else 'Other')
        result.append(dict(item, source_label=label, direct_connection=url in team,
                           candidate_pool='public' if public else 'connection' if connected else 'other',
                           role_dates=role_dates(item.get('analysis', {}))))
    return result


def ranking(job, records, files):
    eligible = {f['candidate_id']:f for f in files if f['status']=='analyzed'}
    reviewed = [r for r in records if r['id'] in eligible and
                (r['has_pdf'] or r.get('source_kind')=='reviewed_page')]
    reviewed.sort(key=lambda r:-r['score'])  # Stable import order within ties.
    result = []
    for index, r in enumerate(reviewed,1):
        f = eligible[r['id']]
        text = f['source']=='reviewed_page'
        rank = result[-1]['rank'] if result and result[-1]['score']==r['score'] else index
        person, analysis = r['candidate'], r['analysis']
        initial = r.get('initial_score',r.get('public_score'))
        dates = role_dates(analysis)
        def position(key):
            p = analysis.get(key,{})
            return ' · '.join(filter(None,[p.get('title'),p.get('company'),p.get('dates'),dates.get(key)]))
        evidence = {e['criterion_id']:e for e in analysis.get('evidence',[])}
        details = []
        for c in job['role'].get('criteria',[]):
            e = evidence.get(c['id'],{})
            details.append((c['importance'].title(), c['requirement'],
                            STATUS.get(e.get('status'),'Not stated'),
                            e.get('explanation',''),e.get('quote','')))
        languages = ' · '.join(l['language']+' ('+STATUS[l['status']]+
            (', '+l['proficiency'] if l.get('proficiency') and l['status']=='stated' else '')+')'+(' — '+l['quote'] if l.get('quote') and l['status']=='stated' else '')
            for l in analysis.get('languages',[]))
        result.append(dict(id=r['id'],rank=rank,score=r['score'],initial=initial,
            delta=r['score']-initial if initial is not None else None,
            name=person['name'],current=position('current'),previous=position('previous'),
            interval=dates.get('interval',''),location=analysis.get('location',''),summary=analysis.get('summary',''),
            languages=languages,details=details,coverage=r.get('coverage'),
            keywords=(r.get('keyword_indicator') or {}).get('score'),
            url=canonical_profile_url(person.get('profile_url','')),
            found=r.get('source_label','Other'), source='Profile text' if text else 'Original PDF',
            path=f"profiles/{index:03d}."+('txt' if text else 'pdf'),
            digest=f['sha256'] if text else r.get('pdf_sha256'),
            check=' · '.join(req for level,req,status,_,_ in details
                             if level=='Required' and status!='Strong')))
    return result


CSS = """
*{box-sizing:border-box}body{background:#f2f5f3;color:#192f2a;font:15px/1.5 system-ui,sans-serif;margin:0}
main{max-width:1060px;margin:auto;padding:32px 18px 64px}header{padding:26px;background:#133e35;border-radius:14px;color:white}
h1,h2,p{margin:0}h1{font-size:clamp(24px,4vw,36px);letter-spacing:-.025em;margin:8px 0}
header small{color:#bbe4d1;letter-spacing:.08em}header p{color:#e2f4eb}aside{margin:16px 0;color:#455e54;font-size:14px}
article{background:white;border:1px solid #dae5df;border-radius:12px;padding:20px;margin:12px 0;overflow-wrap:anywhere}
.top,nav{display:flex;gap:14px;align-items:center;flex-wrap:wrap}.person{flex:1;min-width:min(100%,210px)}
h2{font-size:19px}.rank{font-size:17px;color:#60756d;min-width:34px}.score{font-size:25px;font-weight:700;color:#07614a}
small,.context{font-size:13px;color:#576d64;font-weight:400}.score small{display:block}
article p{margin:10px 0}nav{margin-top:12px}a,summary{color:#075b48;font-weight:600;text-underline-offset:3px}
summary{cursor:pointer;padding:10px 0}details{margin-top:12px;border-top:1px solid #e3e9e6}
.item{padding:9px 0}.item+.item{border-top:1px solid #eee}.item p{margin:4px 0}
.check{color:#75480e;background:#fff6e8;padding:8px 12px;border-radius:6px}
@media print{body{background:white}article{break-inside:avoid}header{background:white;color:#133e35}header p,header small{color:inherit}}
"""


def html_report(title, rows, context):
    parts = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<meta name="referrer" content="no-referrer">',
             '<title>'+escape(title)+' · Candidate review</title><style>'+CSS+'</style></head>',
             '<body><main><header><small>CONFIDENTIAL &nbsp; / &nbsp; RECRUITER REVIEW</small>',
             '<h1>'+escape(title)+'</h1><p>'+escape(context)+'</p></header>',
             '<aside>Ranked by documented job requirements. Equal scores share a rank. '
             'Initial scores use preliminary evidence. Missing evidence needs verification. '
             'Review the original sources before making decisions.</aside>']
    for r in rows:
        change = '' if r['initial'] is None else f"Initial {r['initial']} · {r['delta']:+d} pts"
        parts.append(f"""<article><div class="top"><strong class="rank">#{r['rank']}</strong>
          <div class="person"><h2>{escape(r['name'])}</h2>{escape(r['current'] or 'Current role unconfirmed')}
          <div class="context">Source · {escape(r['found'])} · {escape(r['location'])}</div></div>
          <div class="score">{r['score']} / 100<small>{change}</small></div></div>
          <p>{escape(r['summary'])}</p>""")
        for label,key in [('Previous','previous'),('Timeline','interval'),('Language evidence','languages'),('Verify','check')]:
            if r[key]:
                cls = 'check' if key=='check' else 'context'
                parts.append(f'<p class="{cls}"><b>{label}</b> · {escape(r[key])}</p>')
        parts.append(f"""<nav><a href="{r['path']}" target="_blank" rel="noopener">{r['source']}</a>""")
        if r['url']:
            parts.append('<a target="_blank" rel="noopener noreferrer" href="'+escape(r['url'])+'">LinkedIn profile ↗</a>')
        parts.append('</nav><details><summary>Review job requirements and evidence</summary>')
        for level,requirement,status,reason,quote in r['details']:
            parts.append(f'<div class="item"><small>{level} · {status}</small><br><b>{escape(requirement)}</b>'
                         f'<p>{escape(reason)}</p><div class="context">{escape(quote)}</div></div>')
        parts.append('</details></article>')
    return ''.join(parts)+'</main></body></html>'


def excel_report(title, rows, context, *, include_files=True):
    wb = Workbook()
    wb.remove(wb.active)
    def sheet(name, labels, widths):
        ws = wb.create_sheet(name)
        ws.sheet_view.showGridLines = False
        ws.freeze_panes = 'C4'
        for col,width in enumerate(widths,1):
            ws.column_dimensions[get_column_letter(col)].width = width
        for row,value in [(1,title),(2,context),(3,labels)]:
            if row < 3:
                ws.merge_cells(start_row=row,start_column=1,end_row=row,end_column=len(labels))
            ws.row_dimensions[row].height = 32 if row==1 else 26
            for col,entry in enumerate(value if row==3 else [value],1):
                cell = ws.cell(row,col)
                cell.value = ILLEGAL_CHARACTERS_RE.sub('',entry)
                cell.data_type = 's'
                cell.fill = PatternFill('solid',fgColor=['133E35','E1F0E9','256452'][row-1])
                cell.font = Font(name='Calibri',size=15 if row==1 else 11,bold=row!=2,
                                 color='193E31' if row==2 else 'FFFFFF')
                cell.alignment = Alignment(vertical='center',indent=1)
        return ws

    def add(ws,values,links=None):
        n = ws.max_row+1
        height = 44
        for col,value in enumerate(values,1):
            cell = ws.cell(n,col)
            if isinstance(value,str):
                # Force untrusted names, quotes and summaries to remain literal Excel strings.
                cell.value = ILLEGAL_CHARACTERS_RE.sub('',value)
                cell.data_type = 's'
                width = ws.column_dimensions[cell.column_letter].width-3
                units = sum(2 if ord(ch)>255 else 1 for ch in value)
                height = max(height,20*(1+int(units/width)+value.count('\n'))+12)
            else:
                cell.value = value
            url = (links or {}).get(col)
            if url:
                cell.hyperlink = url
            cell.font = Font(name='Calibri',size=11,bold=col in (1,2,3),
                             color='096C56' if url else '17392E',underline='single' if url else None)
            cell.alignment = Alignment(vertical='center',wrap_text=True,indent=1)
            if n%2==0:
                cell.fill = PatternFill('solid',fgColor='EFF6F2')
        ws.row_dimensions[n].height = min(400,height)

    ranked = sheet('Ranking',['Rank','Candidate','Score / 100','Initial','Change','Current role','Location',
        'Evidence file','LinkedIn','Experience summary','Required items to verify','Language evidence',
        'Previous role','Coverage %','Keywords %','Timeline to verify','Source'],[11,27,17,13,14,40,23,22,18,65,50,37,40,18,18,40,28])
    if not any(row['initial'] is not None for row in rows):
        ranked.column_dimensions['D'].hidden = True
        ranked.column_dimensions['E'].hidden = True
    evidence = sheet('Evidence',['Rank','Candidate','Priority','Requirement','Evidence status',
        'Explanation','Source excerpt'],[11,27,18,48,23,65,65])
    for r in rows:
        add(ranked,[r['rank'],r['name'],r['score'],r['initial'],r['delta'],r['current'],r['location'],
            r['source'],'Profile' if r['url'] else '',r['summary'],r['check'],r['languages'],
            r['previous'],r['coverage'],r['keywords'],r['interval'],r['found']],{8:r['path'] if include_files else None,9:r['url']})
        ranked.cell(ranked.max_row,5).number_format = '+0;-0;0'
        for item in r['details']:
            add(evidence,[r['rank'],r['name'],*item])
    for ws in wb:
        ws.auto_filter.ref = f'A3:{get_column_letter(ws.max_column)}{ws.max_row}'
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def report_data(jid, job):
    records = records_with_sources(jid, job)
    rows = ranking(job,records,store.downloaded_pdfs(jid))
    if not rows:
        raise ValueError('Analyze a PDF or saved profile page before exporting.')
    when = datetime.now(timezone(timedelta(hours=9)))
    title = job['role']['title']
    context = (f"{len(rows)} of {len(records)} profiles reviewed · {len(records)-len(rows)} excluded"
               f" · {when:%Y-%m-%d %H:%M} JST · Job evidence scores for human review")
    return title, rows, context, when


def package(jid, job):
    title, rows, context, when = report_data(jid, job)
    output = SpooledTemporaryFile(max_size=8*1024*1024)
    try:
        with ZipFile(output,'w',compression=ZIP_DEFLATED) as archive:
            archive.writestr('Report.html',html_report(title,rows,context))
            archive.writestr('Candidates.xlsx',excel_report(title,rows,context))
            for row in rows:
                if row['path'].endswith('.pdf'):
                    data = store.get_candidate_pdf(jid,row['id'])
                else:
                    page = store.reviewed_page(jid,row['id'])
                    data = page['text'].encode() if page else None
                if not data or (row['digest'] and sha256(data).hexdigest()!=row['digest']):
                    raise ValueError('The source changed. Refresh results before exporting.')
                archive.writestr(row['path'],data)
        output.seek(0)
        return output, f"Recruiter-review-{when:%Y-%m-%d-%H%M}.zip"
    except Exception:
        output.close()
        raise
