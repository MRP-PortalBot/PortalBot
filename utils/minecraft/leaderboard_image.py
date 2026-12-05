"""Captain leaderboard rendering adapted for guild and season scopes."""
from datetime import timezone
import io
import math

from .daily_timeline import load_font, player_color, row_names


PAGE_SIZE = 10


def hours_minutes(seconds):
    minutes = int(max(0, seconds)/60+0.5)
    return '<1m' if 0 < seconds < 60 else f'{minutes//60:,}h {minutes%60:02d}m'


def page_bounds(page, count):
    pages = max(1, math.ceil(count/PAGE_SIZE))
    return min(max(0, page), pages-1), pages


def render_page(data, page, *, label, subtitle="Credited Realm activity", zone=timezone.utc, background="#101a25", highlight="#f6b46d"):
    from PIL import Image, ImageDraw
    rows, names, updated = data
    page, pages = page_bounds(page, len(rows))
    visible = rows[page*PAGE_SIZE:(page+1)*PAGE_SIZE]
    image = Image.new('RGB', (1200, 286+max(1,len(visible))*76), background)
    draw = ImageDraw.Draw(image)
    title, heading, regular, small = load_font(35,True), load_font(22,True), load_font(19), load_font(15)
    def fit(text, font, width):
        text = ' '.join(str(text).split())
        if draw.textlength(text,font=font) <= width:
            return text
        while text and draw.textlength(text+'…',font=font) > width:
            text=text[:-1]
        return text+'…'
    draw.rectangle((12,12,1187,image.height-13),outline='#304658',width=2)
    for x in (12,1180):
        draw.rectangle((x,12,x+7,19),fill=highlight)
    draw.text((30,25),fit(label.upper(), regular, 1100),font=regular,fill='#64cbe9')
    draw.text((30,58),'PLAYTIME LEADERBOARD',font=title,fill='#e3edf5')
    draw.text((30,104),fit(subtitle, regular, 1100),font=regular,fill='#afc5d7')
    stats = [(str(len(rows)), 'OBSERVED PLAYERS'),
             (hours_minutes(sum(total for _,total in rows)), 'COMBINED ACTIVITY'),
             (hours_minutes(rows[0][1] if rows else 0), 'TOP PLAYER')]
    for i,(value,label) in enumerate(stats):
        x=30+i*385
        draw.rectangle((x,146,x+370,220),fill='#1b2b39')
        draw.text((x+185,152),value,font=load_font(28,True),fill='#e3edf5',anchor='ma')
        draw.text((x+185,193),label,font=small,fill='#9eb6ca',anchor='ma')
    highest=max(1, rows[0][1]) if rows else 1
    for i,(xuid,total) in enumerate(visible):
        rank=page*PAGE_SIZE+i+1
        y=236+i*76
        accent={1:'#e6bf63',2:'#bfcbd7',3:'#d6a17e'}.get(rank,'#9eb6ca')
        draw.rectangle((30,y,1169,y+68),fill='#1b2b39' if rank%2 else '#152331')
        draw.text((42,y+18),f'#{rank}',font=heading,fill=accent)
        first,second=row_names(xuid,names)
        draw.text((112,y+(9 if second else 21)),fit(first,heading,240),font=heading,fill='#e3edf5')
        if second:
            draw.text((112,y+37),fit(second,regular,240),font=regular,fill='#9eb6ca')
        draw.rectangle((372,y+26,1002,y+43),fill='#283949')
        draw.rectangle((372,y+26,372+max(1,630*total/highest),y+43),fill=player_color(xuid))
        draw.text((1154,y+21),hours_minutes(total),font=heading,fill='#e3edf5',anchor='ra')
    if not rows:
        draw.text((42,258),'No recorded observed activity is available for the configured Realm.',font=regular,fill='#afc5d7')
    draw.text((30,image.height-35),f'Page {page+1} of {pages} · Credit: live 100%, timeline-only 50%',font=small,fill='#8fa7bb')
    stamp=updated.replace(tzinfo=timezone.utc).astimezone(zone).strftime('%b %d, %Y %I:%M %p %Z') if updated else 'unavailable'
    draw.text((1170,image.height-35),'Last activity update: '+stamp,font=small,fill='#8fa7bb',anchor='ra')
    output=io.BytesIO()
    image.save(output,format='PNG')
    return output.getvalue()
