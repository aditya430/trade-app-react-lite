"""Complete, paginated RS review from one overview snapshot; no market reloads."""
from datetime import datetime
from io import BytesIO
from math import isfinite
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from app.services.rs_overview import PERIODS, TRANSITIONS

DIMENSIONS={'sector':'Sectors','industry':'Industries','theme':'Themes'}
LABELS={'leading_to_lagging':'Leading -> Lagging','lagging_to_leading':'Lagging -> Leading',
        'new_leading':'Newly Leading','lost_leading':'Lost leadership',
        'new_improving':'Newly Improving','new_lagging':'Newly Lagging'}


def build_overview_pdf(snapshot, sessions=5):
    if sessions not in (1,5,20):
        raise ValueError('Choose 1, 5 or 20 completed sessions.')
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, CondPageBreak

    period=dict(PERIODS)[sessions]
    ink,muted,green,red=map(colors.HexColor,('#182B3A','#526673','#15734C','#B5373E'))
    width,height=landscape(A4);margin=32;usable=width-2*margin
    styles={
        'title':ParagraphStyle('title',fontName='Helvetica-Bold',fontSize=23,leading=28,textColor=ink,spaceAfter=9),
        'h1':ParagraphStyle('h1',fontName='Helvetica-Bold',fontSize=16,leading=20,textColor=ink,spaceAfter=8,keepWithNext=True),
        'h2':ParagraphStyle('h2',fontName='Helvetica-Bold',fontSize=11,leading=15,textColor=ink,spaceBefore=10,spaceAfter=6),
        'body':ParagraphStyle('body',fontName='Helvetica',fontSize=9,leading=13,textColor=ink,spaceAfter=7),
        'note':ParagraphStyle('note',fontName='Helvetica',fontSize=8,leading=11,textColor=muted,spaceAfter=7),
        'cell':ParagraphStyle('cell',fontName='Helvetica',fontSize=8,leading=11,textColor=ink),
        'head':ParagraphStyle('head',fontName='Helvetica-Bold',fontSize=8,leading=11,textColor=colors.white),
    }
    def clean(value):
        # Base-14 fonts: keep names readable without missing Unicode glyphs.
        return str(value).replace('\u2013','-').replace('\u2014','-').replace('\u2192','->').replace('\u2194','<->').replace('\u00d7','x').encode('cp1252','replace').decode('cp1252')
    def p(value,style='body'):
        return Paragraph(escape(clean('--' if value is None else value)),styles[style])
    def number(value,decimals=0,percent=False,signed=False):
        if value is None or not isfinite(float(value)):return '--'
        return f'{value:+,.{decimals}f}' if signed and not percent else f'{value:+,.{decimals}f}%' if signed else f'{value:,.{decimals}f}'+('%' if percent else '')
    def value_cell(value,decimals=2,percent=True,baseline=0):
        if value is None:return p('--','cell')
        text=number(value,decimals,percent,True if percent else False)
        color=green if value>baseline else red if value<baseline else muted
        return Paragraph(f'<font color="{color.hexval()}">{escape(text)}</font>',styles['cell'])
    def table(headers,rows,weights):
        data=[[p(h,'head') for h in headers]]
        data.extend([[v if isinstance(v,Paragraph) else p(v,'cell') for v in row] for row in rows])
        t=Table(data,colWidths=[usable*w/sum(weights) for w in weights],repeatRows=1,hAlign='LEFT')
        t.setStyle(TableStyle([
            ('BACKGROUND',(0,0),(-1,0),ink),('VALIGN',(0,0),(-1,-1),'TOP'),
            ('LEFTPADDING',(0,0),(-1,-1),8),('RIGHTPADDING',(0,0),(-1,-1),8),
            ('TOPPADDING',(0,0),(-1,-1),7),('BOTTOMPADDING',(0,0),(-1,-1),7),
            ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#F3F6F5')]),
            ('LINEBELOW',(0,0),(-1,0),.5,ink),('LINEBELOW',(0,1),(-1,-1),.3,colors.HexColor('#DAE2E5')),
        ]))
        return t
    def section(title):story.extend([p(title,'h1')])
    def subsection(title):story.extend([CondPageBreak(110),p(title,'h2')])
    def empty(message='No qualifying records in this snapshot.'):
        story.append(p(message,'note'))
    def stock_table(rows):
        story.append(table(['Stock','Sector / Industry','RS rating','Trend health','Previous -> Current',f'{sessions}-session return'],[
            [r['symbol'],f"{r.get('sector') or '--'} / {r.get('industry') or '--'}",r.get('rating'),
             f"{r['trend_health']}/5" if r.get('trend_health') is not None else '--',
             f"{r.get('previous_state_'+period,'unavailable').title()} -> {r.get('state','unavailable').title()}",
             value_cell(r.get(f'return_{sessions}d_pct'))] for r in rows],[1.3,3,1,1,2.3,1.4]))

    output=BytesIO();story=[]
    generated=datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d %b %Y, %H:%M IST')
    as_of=snapshot.get('as_of','Unavailable');change=snapshot.get('transitions',{}).get(period,{})
    counts=snapshot.get('stock_counts',{});stocks=snapshot.get('stocks',[])
    story.extend([p('Relative Strength | Overview report','title'),
                  p(f"{snapshot.get('universe_label','--')}  |  As of {as_of}  |  Benchmark: {snapshot.get('benchmark_label','--')}"),
                  p(f"Selected review: {sessions} completed session{'s' if sessions!=1 else ''} | {change.get('comparison_date') or 'Unavailable'} to {as_of} | Generated {generated}",'note')])
    section('Leadership at a glance')
    story.append(table(['Stocks','Rated','RS rating >85','Leading','Improving','Lagging','Trend health 5/5'],[
        [counts.get(k) for k in ('total','rated','above_85','leading','improving','lagging','trend_health_5')]], [1]*7))
    story.append(Spacer(1,12));subsection('Leadership changes | 1, 5 and 20 sessions')
    story.append(table(['Completed sessions','Comparison date','Comparable stocks',*[LABELS[k] for k in TRANSITIONS]],[
        [offset,snapshot['transitions'].get(label,{}).get('comparison_date'),
         snapshot['transitions'].get(label,{}).get('comparable_stocks'),
         *[snapshot['transitions'].get(label,{}).get('counts',{}).get(k) for k in TRANSITIONS]] for offset,label in PERIODS],
        [1.2,1.5,1.1,1.2,1.2,1.2,1.2,1.2,1.2]))
    story.append(p('Changes compare the two endpoint states, not every transition during the window. Newly Leading includes Lagging -> Leading; transition lists overlap and must not be added together. Missing comparison history is shown as --, never as zero.','note'))
    section('Snapshot coverage')
    story.append(p(f"Stock rotation: {counts.get('rotation_available','--')}/{counts.get('total','--')} available. Comparable over selected window: {change.get('comparable_stocks','--')}/{counts.get('total','--')}. Fixed Nifty 750 rating reference: {snapshot.get('reference_eligible','--')}/{snapshot.get('reference_total','--')} eligible. Expected completed session: {snapshot.get('expected_session') or '--'}."))
    if not snapshot.get('fresh'):story.append(p('STALE SNAPSHOT: this report does not have verified coverage for the expected completed session.','note'))
    for key in ('warning','archive_warning','rotation_warning'):
        if snapshot.get(key):story.append(p(snapshot[key],'note'))
    story.append(p('All qualifying rows are included, independently of the screen search, selected stock list or collapsed groups. This is a research review, not a trade recommendation or a probability of success.','note'))

    for dimension,title in DIMENSIONS.items():
        story.append(PageBreak());section(f'{title} | top 5 and bottom 5')
        story.append(p('Ordered by the existing long-term 1-99 group RS rating, not short-term return. Small populations or ties can make the top and bottom lists overlap.','note'))
        for key,label in (('top_groups','Top 5'),('bottom_groups','Bottom 5')):
            rows=snapshot.get(key,{}).get(dimension,[])
            subsection(label)
            if rows:
                story.append(table(['Group','RS rating','Rank change 1 / 5 sessions',f'{sessions}-session return','Rotation','Coverage'],[
                    [r['name'],(r.get('strength') or {}).get('rating'),
                     f"{number((r.get('strength') or {}).get('rank_change_1d'),signed=True)} / {number((r.get('strength') or {}).get('rank_change_1w'),signed=True)}",
                     value_cell(r.get(f'return_{sessions}d_pct')),r.get('state','unavailable').title(),
                     f"{r.get('count','--')}/{r.get('total_stocks','--')} stocks"] for r in rows],[3,1,1.8,1.5,1.3,1.4]))
            else:empty('No eligible rated groups. A rating requires at least 3 stocks and 70% complete 253-session history.')

    for dimension,title in DIMENSIONS.items():
        r=snapshot.get('rotation_summary',{}).get(dimension,{})
        gchange=r.get('transitions',{}).get(period,{})
        story.append(PageBreak());section(f'Group rotation | {title.lower()}')
        story.append(p(f"{r.get('available',0)}/{r.get('total',0)} groups available. {gchange.get('comparable_groups',0)} comparable over {sessions} sessions. Rotation always uses 20-session relative growth and 5-session RS momentum; the review selector changes only the comparison window.",'note'))
        story.append(table(['Leading','Improving','Newly Leading',f'New breakouts / {sessions} sessions','Early-recovery qualified'],[
            [r.get('counts',{}).get('leading'),r.get('counts',{}).get('improving'),gchange.get('counts',{}).get('new_leading'),gchange.get('new_breakouts'),r.get('early_recovery')]], [1,1,1,1.6,1.6]))
        for state in ('improving','leading'):
            rows=r.get(state,[]);subsection(f'{state.title()} groups | all {len(rows)}')
            if not rows:empty();continue
            story.append(table(['Group','RS rating','Previous state','RS 20-session','RS momentum %',f'{sessions}-session return','Confirmation'],[
                [v['name'],(v.get('strength') or {}).get('rating'),v.get('previous_state_'+period,'unavailable').title(),
                 value_cell(v.get('rs_20d'),3,False,1),value_cell(v.get('momentum_pct')),value_cell(v.get(f'return_{sessions}d_pct')),
                 'Breakout confirmed' if v.get('breakout_confirmed') else 'Early recovery' if v.get('early_watch') else 'Quadrant only'] for v in rows],
                [2.6,.9,1.3,1.2,1.2,1.2,1.6]))

    story.append(PageBreak());high=[r for r in stocks if r.get('rating') is not None and r['rating']>85]
    section(f'Stocks rated above 85 | all {len(high)}')
    if high:stock_table(high)
    else:empty('No stocks have an available RS rating strictly above 85.')

    story.append(PageBreak());section(f'Stock leadership changes | {sessions} sessions')
    story.append(p(f"Comparison: {change.get('comparison_date') or 'Unavailable'} to {as_of}. {change.get('comparable_stocks',0)} comparable; {change.get('unavailable_stocks',0)} unavailable.",'note'))
    for key in TRANSITIONS:
        rows=[r for r in stocks if r.get('changes_'+period,{}).get(key) is True]
        available=change.get('counts',{}).get(key)
        subsection(f'{LABELS[key]} | {number(available)}')
        if rows:stock_table(rows)
        else:empty('Comparison unavailable: required historical prices are missing.' if available is None else 'No stocks made this endpoint transition.')

    story.extend([Spacer(1,16),p('How to read the report','h1'),p(snapshot.get('method',''),'note'),
        p('Leading: RS above 1 and positive momentum. Improving: RS below 1 and positive momentum. Weakening: RS above 1 and negative momentum. Lagging: RS below 1 and negative momentum. Equality is neutral. A high long-term rating can coexist with weakening short-term rotation.','note'),
        p('Group returns use equal-weight daily-rebalanced price baskets; price returns exclude dividends. Themes can share stocks. Historical comparisons use current classifications and membership, with group cohort changes suppressed. Ratings retain their existing lookbacks; choosing 1, 5 or 20 sessions does not turn them into short-term ratings.','note')])

    def footer(canvas,doc):
        canvas.saveState();canvas.setStrokeColor(colors.HexColor('#DAE2E5'));canvas.line(margin,30,width-margin,30)
        canvas.setFont('Helvetica',8);canvas.setFillColor(muted)
        canvas.drawString(margin,18,clean(f'TA App | RS overview | {as_of} | {sessions} sessions | {snapshot.get("snapshot_id", "")}'))
        canvas.drawRightString(width-margin,18,f'Page {doc.page}');canvas.restoreState()
    doc=SimpleDocTemplate(output,pagesize=(width,height),leftMargin=margin,rightMargin=margin,topMargin=margin,bottomMargin=43,
                          title=f'RS overview - {as_of} - {sessions} sessions',author='TA App')
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    return output.getvalue()
