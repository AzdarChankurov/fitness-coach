"""Read-only, bounded GymUp reports. No SQL, file paths or URLs from the model."""
import calendar
import datetime as dt
import json
import re
from collections import Counter

UNITS = {"weight":"кг", "reps":"повт.", "time":"мин", "distance":"км",
         "sets":"подходы", "duration_minutes":"мин"}


def describe_set(values, short=False):
    """Keep 0, drop absent fields. Units match the configured GymUp log."""
    parts=[]
    labels={"weight":"вес ", "reps":"повт.: ", "time":"время ", "distance":"дистанция "}
    for key in labels:
        value=values.get(key)
        if value is not None:
            amount=str(number(value)).replace(".",",")
            unit=UNITS[key] if short or key!="reps" else ""
            parts.append(("" if short else labels[key])+amount+(" "+unit if unit else ""))
    return (", " if short else " · ").join(parts)


def label_answer(text, sources):
    """Expand an unlabeled load/repetition pair only if the input confirms it."""
    if not re.search(r"\d\s*[×хxХX]\s*\d",text):
        return text
    known=set()
    def scan(value):
        if isinstance(value,dict):
            if "weight" in value and "reps" in value:
                known.add(describe_set(value,short=True))
            for child in value.values():
                scan(child)
        elif isinstance(value,list):
            for child in value:
                scan(child)
        elif isinstance(value,str) and " кг, " in value and "повт." in value:
            known.add(value)
    for section in sources:
        scan(section)
    def replace(m):
        left,right=m[1].replace(".",","),m[2].replace(".",",")
        pair=f"{left} кг, {right} повт."
        return pair if pair in known else m[0]
    return re.sub(r"(?<![\d.,×])(\d+(?:[.,]\d+)?)\s*[×хxХX]\s*(\d+)(?!\d|\s*(?:кг|повт|раз\b|мин|км|[xх×]))",
                  replace,text)

GUIDE = ("Напиши период, например «всё», «30 дней», «2026-01», «2026» или "
         "«01.01.2026 31.03.2026». После периода можно добавить вопрос.")
PROMPT = ("Проанализируй прогресс за выбранный период. Сопоставь одинаковые упражнения "
          "по датам и подходам, отметь регулярность и ограничения данных. Предложи следующий шаг.")
TOOL = {
    "type": "function", "name": "gymup_history", "strict": True,
    "description": ("Чтение тренировок GymUp за произвольные даты включительно. "
                    "Для сравнения можно запросить до двух периодов отдельными вызовами за один раз. "
                    "Если упражнения нет в сводке, можно искать по части названия."),
    "parameters": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "start": {"type":["string","null"], "description":"YYYY-MM-DD, null с начала истории"},
            "end": {"type":["string","null"], "description":"YYYY-MM-DD, null по конец истории"},
            "exercise": {"type":["string","null"], "description":"ID или часть названия. null для всех"},
        },
        "required":["start","end","exercise"]
    }
}


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def as_date(text):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        result = dt.date.fromisoformat(text)
    elif re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", text):
        result = dt.datetime.strptime(text, "%d.%m.%Y").date()
    else:
        raise ValueError
    if not 1900 <= result.year <= 2200:
        raise ValueError
    return result


def period(text, today):
    """Return optional inclusive local dates and the remaining user question."""
    text = text.strip()
    m = re.match(r"(?i)^(?:all|вс[её](?: время)?|вся история|за вс[её] время)(?=\s|$)", text)
    if m:
        return (None, None), text[m.end():].strip()
    m = re.match(r"(?i)^(?:за\s+)?(?:последние\s+)?(\d{1,5})\s*(?:дней|дня|день|д|d)(?=\s|$)", text)
    if m and 1 <= int(m[1]) <= 36500:
        return (today - dt.timedelta(days=int(m[1])-1), today), text[m.end():].strip()
    d = r"(\d{1,2}\.\d{1,2}\.\d{4}|\d{4}-\d{2}-\d{2})"
    m = re.match(r"(?i)^(?:с\s+)?"+d+r"(?:(?:\s+(?:(?:по|до|[-–—])\s+)?|\s*…\s*)"+d+r")?(?=\s|$)",text)
    if m:
        lo, hi = as_date(m[1]), as_date(m[2] or m[1])
        tail = text[m.end():].strip()
        if lo > hi or re.match(r"(?i)^(?:\d+[.-]|по\b|до\b|[-–—])",tail):
            raise ValueError
        return (lo, hi), tail
    m = re.match(r"^(\d{4})(?:-(\d{2}))?(?=\s|$)", text)
    if m and 1900 <= int(m[1]) <= 2200:
        year = int(m[1])
        first, last = (int(m[2]),int(m[2])) if m[2] else (1,12)
        return (dt.date(year,first,1),dt.date(year,last,calendar.monthrange(year,last)[1])), text[m.end():].strip()
    raise ValueError


def bounds(window, zone):
    lo, hi = window
    def midnight(day):
        return int(dt.datetime.combine(day,dt.time.min,tzinfo=zone).timestamp()) * 1000
    return (midnight(lo) if lo else 0, midnight(hi+dt.timedelta(days=1)) if hi else 10**13)


def label(window):
    lo,hi = window
    if not lo and not hi:
        return "вся история"
    return (lo.strftime("%d.%m.%Y") if lo else "начало") + " — " + (hi.strftime("%d.%m.%Y") if hi else "сейчас")


def number(x):
    return int(x) if type(x) is float and x.is_integer() else x


def encode_sets(sets):
    return ["подходы", [describe_set(s,short=True) for s in sets]]


def stats(sets):
    result = {"sets":len(sets)}
    for k in ("reps","distance","time"):
        vs = [s[k] for s in sets if k in s]
        if vs:
            result[k] = number(round(sum(vs),6))
    weighted = [s for s in sets if "weight" in s]
    if weighted:
        top = max(weighted,key=lambda st:(st["weight"],st.get("reps",0)))
        result["top_set"] = {k:number(top[k]) for k in ("weight","reps") if k in top}
    elif "reps" in result:
        result["max_reps"] = number(max(s["reps"] for s in sets if "reps" in s))
    return result


def report(db, zone, window=(None,None), exercise=None, *, details=True, limit=20000):
    """Scan every matching row, bound the outgoing JSON independently of diary size."""
    lo, hi = bounds(window,zone)
    filt = (exercise or "").strip().casefold().replace("ё","е")
    rows = db.cx.execute("""SELECT started,body FROM gymup_workout
                           WHERE started>=? AND started<? ORDER BY started,source_id""",(lo,hi))
    data = {"range":label(window),"workouts":0,"sets":0,"first":None,"last":None,
            "units":UNITS,
            "last_checked":db.get("gymup_last_success") or None,
            "sync_paused":db.get("gymup_paused")=="1","sync_failed":bool(db.get("gymup_error"))}
    if filt:
        data["filter"] = filt
    months, totals, names, sessions = Counter(), {}, {}, []
    room = limit
    for start,raw in rows:
        item=json.loads(raw)
        date=dt.datetime.fromtimestamp(start/1000,zone).isoformat(timespec="minutes")
        grouped, blocks = {}, []
        for ex in item["exercises"]:
            name = ex["name"]
            eid = ex.get("id")
            if filt and not (str(eid)==filt if filt.isdecimal() else filt in name.casefold().replace("ё","е")):
                continue
            # Legacy imports without exercise IDs must not conflate different unknown exercises.
            key = str(eid) if eid is not None else "?" + name
            names[key]=name
            sets=ex["sets"]
            if details:
                blocks.append([key,*encode_sets(sets)])
            data["sets"] += len(sets)
            grouped.setdefault(key,[]).extend(sets)
        if not grouped:
            continue
        data["workouts"]+=1
        data["first"]=data["first"] or date
        data["last"]=date
        months[date[:7]]+=1
        if details:
            session=[date,item.get("duration_minutes"),item.get("name",""),blocks]
            room -= len(compact(session))+1
            if room<0:
                details=False
                sessions.clear()
            else:
                sessions.append(session)
        for key, sets in grouped.items():
            summary=stats(sets)
            row=totals.setdefault(key,{"id":key,"workouts":0,"sets":0,"first":[date,summary]})
            row["workouts"]+=1
            row["sets"]+=len(sets)
            row["last"]=[date,summary]
            for k in ("reps","time","distance"):
                if k in summary:
                    row[k]=number(round(row.get(k,0)+summary[k],6))
            top=summary.get("top_set")
            if top:
                old=row.get("peak",[None,{}])[1]
                if not old or (top["weight"],top.get("reps",0)) > (old["weight"],old.get("reps",0)):
                    row["peak"]=[date,top]
    data["exercise_count"]=len(totals)
    data["mode"]="sets" if details else "summary"
    if details:
        exact={**data,"names":names,"sessions":sessions,
               "layout":"[дата,минуты,занятие,[[id,подходы,список подписанных подходов]]]. Один элемент списка = один подход."}
        if len(compact(exact))<=limit:
            return exact
    data["mode"]="summary"
    data["exercises"]=[]
    data["omitted_exercises"]=len(totals)
    if len(compact(months)) < limit//4:
        data["by_month"]=dict(months)
    else:
        years=Counter()
        for m,n in months.items():
            years[m[:4]]+=n
        if len(compact(years)) < limit//4:
            data["by_year"]=dict(years)
    room=limit-len(compact(data))-8
    for key in sorted(totals,key=lambda k:-totals[k]["workouts"]):
        entry={**totals[key],"name":names[key]}
        size=len(compact(entry))+1
        if size>room:
            continue
        data["exercises"].append(entry)
        data["omitted_exercises"]-=1
        room-=size
    return data


def tool_output(db, zone, arguments, scope=(None,None)):
    """Restrict every model lookup to the owner's requested interval."""
    try:
        args=json.loads(arguments)
        if not isinstance(args,dict) or set(args)!={"start","end","exercise"}:
            raise ValueError
        if any(v is not None and (not isinstance(v,str) or len(v)>120) for v in args.values()):
            raise ValueError
        lo=as_date(args["start"]) if args["start"] is not None else scope[0]
        hi=as_date(args["end"]) if args["end"] is not None else scope[1]
        if ((scope[0] and lo<scope[0]) or (scope[1] and hi>scope[1]) or (lo and hi and lo>hi)):
            raise ValueError
        return compact(report(db,zone,(lo,hi),args["exercise"],limit=15000))
    except (ValueError,TypeError,RecursionError):
        return compact({"error":"Некорректный диапазон или фильтр. Даты должны входить в выбранный период."})


def overview(data):
    lines = ["GymUp · "+data["range"],
             f'Тренировок — {data["workouts"]}, подходов — {data["sets"]}, упражнений — {data["exercise_count"]}.']
    if data["workouts"]:
        lines.append(f'По факту с {data["first"][:10]} по {data["last"][:10]}.')
    if data["sync_failed"]:
        lines.append("Последняя проверка не удалась. Данные могут быть устаревшими.")
    if data["sync_paused"]:
        lines.append("Загрузка приостановлена.")
    if data["mode"]=="sets":
        lines.append("В выбранный анализ войдут все записанные подходы.")
        lines.append(", ".join(list(data["names"].values())[:15]))
    else:
        lines.append("Сводка учитывает все подходы. ИИ может запросить детали по датам и упражнениям.")
        for item in data["exercises"][:18]:
            lines.append(f'• {item["name"]} — тренировок {item["workouts"]}, подходов {item["sets"]}')
        omitted=data["exercise_count"]-min(18,len(data["exercises"]))
        if omitted:
            lines.append(f"Ещё упражнений — {omitted}.")
    return "\n".join(lines)
