"""Publication-time ordering for retrieval views. Acquisition still controls retention."""

from datetime import datetime, timedelta, timezone
import re

from persona_runtime.memory import recall_policy

RECENT_DAYS = 30
_UNKNOWN_PRIORITY = 0.0625
_CALENDAR = r"(20[0-9]{2})[-./年]([0-9]{1,2})[-./月]([0-9]{1,2})(?:日)?"
_CLOCK = r"(?:[ T]+([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))?)?"
_CLOCK_ZONE = r"(Z|[+-][0-9]{2}:?[0-9]{2})?"
_STAMP = re.compile(_CALENDAR+_CLOCK+_CLOCK_ZONE)
_UPDATED = re.compile(r"^\s*(?:最后更新|更新時間|更新时间|last updated|last modified|updated(?: at)?|dateModified)\s*[:：]?\s*", re.I)
_PUBLISHED = re.compile(r"(?:发表时间|發表時間|发布时间|發布時間|发布于|發佈於|published(?: at)?|datePublished)\s*[:：]?\s*", re.I)
_HEADER = re.compile(r"^\s*(?:(?:公告|新聞|新闻|通告|资讯|資訊)\s*)?$")
_DECORATION = re.compile(r"^\s*(?:评论\s*\d+|\d+\s*(?:评论|点赞|收藏)|[·|｜]|$)")
_HISTORICAL = re.compile(r"截至|当时|那时|开服|首发|历史|最初|原版|最早|回顾|过去|往年|\bas.of\b|\bfirst released\b|\barchive\b",re.I)
_CURRENT = re.compile(r"最新|最近|近期|目前|现在|当前|本周|本月|同期|复刻|新\s*(?:up|角色|赛季|版本)|前瞻|实时|\b(?:latest|recent|current|today|this week|this month)\b",re.I)
_DATE_OPERATOR = re.compile(r"(?<!\S)(?:after|before):",re.I)


def moment(value):
    if not isinstance(value,(str,datetime)):
        return None
    try:
        date=value if isinstance(value,datetime) else datetime.fromisoformat(value.strip())
        return (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError,OverflowError):
        return None


def _stamp(match):
    year,month,day,hour,minute,second,zone=match.groups()
    iso=f'{int(year):04d}-{int(month):02d}-{int(day):02d}'
    if hour:
        iso+=f'T{int(hour):02d}:{int(minute):02d}:{int(second or 0):02d}'+(zone or '')
    return iso if moment(iso) is not None else None


def page_dates(content):
    """Read date metadata near the document header, independent of site or topic."""
    dates={}
    for line in (content or '')[:2400].splitlines()[:24]:
        update=_UPDATED.match(line)
        if update:
            match=_STAMP.match(line,update.end())
            if match and (stamp:=_stamp(match)):
                dates.setdefault('updated_at',stamp)
        match=next((m for m in _STAMP.finditer(line)
                    if _PUBLISHED.search(line[:m.start()].rstrip()) or
                    (re.match(r'^\s*(?:来源|來源|作者|日期|时间|時間)',line) and
                     re.search(r'(?:日期|时间|時間)\s*[:：]?\s*$',line[:m.start()])) or
                    (_HEADER.fullmatch(line[:m.start()]) and _DECORATION.match(line[m.end():]))),None)
        if match and not update and (stamp:=_stamp(match)):
            dates.setdefault('date',stamp)
    return dates


def timestamp(row):
    for field in ('updated_at','date','published_at'):
        if (at:=moment(row.get(field))) is not None:
            return at
    return None


def chronology(row, as_of):
    at=timestamp(row)
    if at is None or at>as_of+86400:
        return _UNKNOWN_PRIORITY
    return recall_policy.priority('native',1.0,min(at,as_of),as_of)


def historical(query):
    from persona_runtime.retrieval.knowledge_filing import query_cutoff
    return bool(_HISTORICAL.search(query) or _DATE_OPERATOR.search(query) or _STAMP.search(query)
                or query_cutoff(query) is not None)


def order(rows, as_of, query=''):
    if as_of is None or historical(query):
        return list(rows)
    return sorted(rows,key=lambda row:-chronology(row,as_of))


def probe_query(query, results, as_of):
    """Offer one dated discovery query for an undersupplied current-information request."""
    if as_of is None or not _CURRENT.search(query) or historical(query):
        return None
    from persona_runtime.retrieval.knowledge_revisions import query_parts
    if query_parts(query)[0]:
        return None
    floor=as_of-RECENT_DAYS*86400
    if results and all((at:=timestamp(row)) is not None and floor<=at<=as_of+86400 for row in results):
        return None
    cutoff=datetime.fromtimestamp(as_of,timezone.utc)-timedelta(days=RECENT_DAYS)
    suffix=' after:'+cutoff.date().isoformat()
    return query+suffix if len(query)+len(suffix)<=128 else None
