"""History, privacy, directory reconciliation, and simulated Responses API tests."""
import contextlib
import datetime as dt
import json
import sqlite3
import time
import unittest
from unittest.mock import patch
import bot
import gymup_sync as sync
import training_history as history
import test_upgrade
from test_menu import update


def call_item(index, start=None, end=None, exercise=None):
    return {"type":"function_call","name":"gymup_history","call_id":f"test-{index}",
            "arguments":json.dumps({"start":start,"end":end,"exercise":exercise})}


def fake_response(items, inputs=200, outputs=100):
    return {"status":"completed","output":items,"usage":{"input_tokens":inputs,"output_tokens":outputs}}


def answer():
    return fake_response([{"type":"message","content":[{"type":"output_text","text":"Ответ тренера"}]}])


class HistoryTests(unittest.TestCase):
    setUp = test_upgrade.UpgradeTests.setUp
    send = test_upgrade.UpgradeTests.send
    fake_download = test_upgrade.UpgradeTests.fake_download
    run_link = test_upgrade.UpgradeTests.run_link

    def add(self, key, date, sets=2, name="Жим", eid=11):
        day=dt.datetime.fromisoformat(date).replace(tzinfo=self.zone)
        t=int(day.timestamp()*1000)
        body={"date":day.isoformat(),"duration_minutes":50,"name":"",
              "exercises":[{"id":eid,"name":name,
                "sets":[{"weight":float(40+key),"reps":6},{"weight":30.0,"reps":12}][:sets]
                       +[{"weight":35,"reps":8}]*max(0,sets-2)}]}
        self.db.cx.execute("INSERT INTO gymup_workout VALUES(?,?,?,?)",(key,t,t+3000000,bot.compact(body)))

    def add_days(self,count):
        with self.db.cx:
            for i in range(count):
                self.add(i+1,(dt.date(2020,1,1)+dt.timedelta(days=i)).isoformat())

    def code(self):
        return sync.current_offer(self.db.cx)["code"]

    def confirm(self):
        return self.send("✅ Подтверждаю "+self.code())

    def n(self):
        return self.db.cx.execute("SELECT COUNT(*) FROM gymup_workout").fetchone()[0]

    def test_calendar_parser(self):
        day=dt.date(2026,1,3)
        for text,first,last,q in [
            ("всё",None,None,""),("все время Прогресс",None,None,"Прогресс"),
            ("2024-02","2024-02-01","2024-02-29",""),("2025","2025-01-01","2025-12-31",""),
            ("с 2.1.2025 по 1.2.2025 Сравни жим","2025-01-02","2025-02-01","Сравни жим"),
            ("2024-04-04 2024-04-06","2024-04-04","2024-04-06",""),
            ("7 дней","2025-12-28","2026-01-03",""),("01.02.2024","2024-02-01","2024-02-01","")]:
            dates,question=history.period(text,day)
            self.assertEqual(tuple(d.isoformat() if d else d for d in dates),(first,last))
            self.assertEqual(question,q)

    def test_bad_range_and_no_data_free(self):
        for arg in ("","31.02.2026","2025-13","2025-06-05 2025-06-02","нет","0 дней","2025-02"):
            self.send("/analyze "+arg)
        self.assertIn("нет завершённых",self.tg.sent[-1][1])
        self.assertEqual(self.ai.calls,0)
        self.assertFalse(self.db.spent(bot.budget_month()))

    def test_timezone_and_end_inclusive_and_scope(self):
        with self.db.cx:
            self.add(1,"2022-01-31T23:59",1,"До периода")
            self.add(2,"2022-02-01T00:00")
            self.add(3,"2022-02-28T23:59:59.999")
            self.add(4,"2022-03-01T00:00",name="После периода")
        self.db.add_history("Старое сообщение","Не подмешивать")
        self.db.set("plan","Старый план")
        self.db.add("2020","workout","Вне дат")
        self.send("📅 Анализ за период (ИИ)")
        with patch.object(self.ai,"answer",wraps=self.ai.answer) as mock:
            self.send("01.02.2022 28.02.2022 Как изменился жим?")
        raw=mock.call_args.args[0]
        ctx=json.loads(raw)
        self.assertEqual(ctx["gymup"]["workouts"],2)
        self.assertEqual(ctx["gymup"]["sets"],4)
        self.assertIn("изменился жим",raw)
        for hidden in ["До периода","После периода","Не подмешивать","Старый план","Вне дат"]:
            self.assertNotIn(hidden,raw)

    def test_all_28_727_and_preview(self):
        with self.db.cx:
            for i in range(28):
                self.add(i+1,f"2026-01-{i+1:02d}",25 if i==0 else 26,"Пример",171)
        self.assertIn("727",self.send("/gymup context всё"))
        self.assertEqual(self.ai.calls,0)
        with patch.object(self.ai,"answer",wraps=self.ai.answer) as mock:
            self.send("📚 Вся история (ИИ)")
        data=json.loads(mock.call_args.args[0])["gymup"]
        self.assertEqual(data["workouts"],28)
        self.assertEqual(len(data["sessions"]),28)
        self.assertEqual(sum(len(s[3][0][2]) for s in data["sessions"]),727)
        self.assertFalse(mock.call_args.kwargs["lookup"])

    def test_large_history_first_last_peak_and_totals(self):
        self.add_days(2400)
        data=history.report(self.db,self.zone)
        self.assertEqual(data["mode"],"summary")
        self.assertLessEqual(len(bot.compact(data)),20000)
        self.assertEqual(sum(data["by_month"].values()),2400)
        entry=data["exercises"][0]
        self.assertEqual(entry["sets"],4800)
        self.assertEqual(entry["reps"],2400*18)
        self.assertEqual(entry["first"][1]["top_set"],{"weight":41,"reps":6})
        self.assertEqual(entry["last"][1]["top_set"],{"weight":2440,"reps":6})
        self.assertEqual(entry["peak"][1],{"weight":2440,"reps":6})
        self.assertEqual(json.loads(history.tool_output(self.db,self.zone,
            call_item(1,"2020-01-01","2020-01-02","жиМ")["arguments"]))["workouts"],2)

    def test_tool_fetch_much_older_data_and_charge_both(self):
        self.add_days(100)
        self.coach.ai=bot.OpenAI("fake-key",self.ai.model)
        items=[{"type":"reasoning","encrypted_content":"opaque","summary":[]},
               call_item(1,"2020-01-01","2020-01-07","11"),call_item(2,"2020-02-01","2020-02-29","жим")]
        with patch("bot.req",side_effect=[fake_response(items),answer()]) as http:
            self.assertIn("Ответ тренера",self.send("Сравни жим за первую неделю января и февраль 2020"))
        self.assertEqual(http.call_count,2)
        first,last=[c.args[1] for c in http.call_args_list]
        self.assertFalse(first["store"])
        self.assertFalse(last["store"])
        self.assertEqual(first["tools"][0]["name"],"gymup_history")
        self.assertEqual(last["tool_choice"],"none")
        self.assertEqual(last["input"][1:4],items)
        results=last["input"][-2:]
        self.assertEqual([x["call_id"] for x in results],["test-1","test-2"])
        self.assertEqual([json.loads(x["output"])["workouts"] for x in results],[7,29])
        self.assertEqual(self.db.spent(bot.budget_month()),2*bot.micros(self.ai.model,200,100))

    def test_lookup_guard(self):
        self.add_days(7)
        scope=(dt.date(2020,1,2),dt.date(2020,1,4))
        for args in ["{}","null","wrong",call_item(0,"2019-12-01")["arguments"],
                     call_item(0,None,"2021-01-01")["arguments"],call_item(0,None,None,33)["arguments"]]:
            self.assertIn("error",json.loads(history.tool_output(self.db,self.zone,args,scope)))
        data=json.loads(history.tool_output(self.db,self.zone,call_item(0)["arguments"],scope))
        self.assertEqual(data["workouts"],3)
        self.assertEqual(self.n(),7)

    def test_second_call_budget_and_failure(self):
        self.add_days(10)
        self.coach.ai=bot.OpenAI("fake-key",self.ai.model)
        def first(*a,**kw):
            self.coach.cap=1000
            return fake_response([call_item(1)])
        with patch("bot.req",side_effect=first) as http:
            self.assertIn("Первый запрос учтён",self.send("Сравни результаты"))
            self.assertEqual(http.call_count,1)
        self.coach.cap=5_000_000
        with patch("bot.req",side_effect=[fake_response([call_item(1)]),bot.APIError(400)]), \
             self.assertLogs("fitness-coach",level="WARNING"):
            self.assertIn("Первый запрос учтён",self.send("Повтори"))
        self.assertEqual(self.db.spent(bot.budget_month()),1400)

    def test_reconcile_requires_explicit_confirmation(self):
        self.run_link()
        with self.db.cx:
            self.add(99,"2024-02-01")
        self.send("/sync")
        self.run_link()
        self.coach.due()
        self.assertEqual(self.n(),2)
        self.send("🔎 Сверить с Диском")
        self.run_link()
        self.coach.due()
        self.assertIn("Только у бота — 1",self.tg.sent[-1][1])
        self.assertEqual(self.n(),2)
        code=self.code()
        self.coach.handle(update("/confirm "+code,uid=456))
        self.coach.handle(update("/confirm "+code,chat_type="group"))
        self.assertEqual(self.n(),2)
        self.assertIn("Удалено",self.confirm())
        self.assertEqual(self.n(),1)
        self.assertIn("Подтягивания",self.send("/gymup last"))
        self.assertIn("Ничего не удалено",self.send("/confirm "+code))
        self.assertEqual(self.ai.calls,0)

    def test_empty_snapshot_and_failed_download(self):
        self.run_link()
        with contextlib.closing(sqlite3.connect(self.backup)) as c,c:
            c.execute("DELETE FROM training")
        self.send("/gymup reconcile")
        self.run_link()
        self.coach.due()
        self.assertIn("пуст",self.tg.sent[-1][1])
        self.assertIsNone(sync.current_offer(self.db.cx))
        self.assertEqual(self.n(),1)
        self.backup.write_bytes(b"corrupt")
        self.send("/gymup reconcile")
        with self.assertRaises(SystemExit), self.assertLogs("gymup",level="ERROR"):
            self.run_link()
        self.assertEqual(self.n(),1)
        self.assertIsNone(sync.current_offer(self.db.cx))

    def test_clear_only_gymup_then_resume(self):
        self.run_link()
        self.db.add("today","food","Омлет")
        self.db.set("profile","Анкета")
        self.db.set("plan","План")
        self.db.add_history("Старый вопрос","Старый вывод")
        self.send("🧹 Очистить GymUp")
        self.assertEqual(self.n(),1)
        self.assertIn("на паузе",self.confirm())
        self.assertEqual(self.n(),0)
        self.assertEqual(self.db.get("profile"),"Анкета")
        self.assertEqual(self.db.get("plan"),"План")
        self.assertEqual(self.db.recent()[0]["value"],"Омлет")
        self.assertEqual(self.db.history(),[])
        self.assertEqual(self.db.get("owner"),"123")
        self.run_link()
        self.assertEqual(self.n(),0)
        self.send("/gymup resume")
        self.run_link()
        self.assertEqual(self.n(),1)

    def test_cancel_wrong_and_expired(self):
        self.run_link()
        for how in ["cancel","wrong","expired","changed"]:
            self.send("/gymup clear")
            code=self.code()
            if how=="cancel":
                self.send("❌ Отмена")
            if how=="wrong":
                self.send("/confirm 0")
            if how=="changed":
                self.db.set("gymup_marker","another")
            with patch.object(sync.time,"time",return_value=time.time()+(700 if how=="expired" else 0)):
                self.assertIn("Ничего не удалено",self.send("/confirm "+code))
            self.assertEqual(self.n(),1)
        self.assertEqual(self.ai.calls,0)

    def test_memory_separate(self):
        self.run_link()
        self.db.add_history("question","answer")
        self.send("💬 Забыть диалог")
        self.assertTrue(self.db.history())
        self.confirm()
        self.assertFalse(self.db.history())
        self.assertEqual(self.n(),1)
        self.assertNotEqual(self.db.get("gymup_paused"),"1")
        self.db.add_history("new","test")
        self.assertEqual(len(self.db.history()),2)
