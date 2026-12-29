import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
import bot
from fitness_menu import BACK,CANCEL

class Telegram:
    def __init__(self): self.sent=[]
    def send(self,chat,text,reply_markup=None): self.sent.append((chat,text,reply_markup))
class AI:
    model="gpt-6.1-terra"
    def __init__(self): self.calls=0
    def answer(self,prompt,**kwargs):
        self.calls+=1
        return "Тестовый ответ",{"input_tokens":100,"output_tokens":30}
def update(text,uid=123,chat_type="private"):
    return {"message":{"text":text,"chat":{"type":chat_type,"id":uid},"from":{"id":uid}}}
class MenuTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=bot.DB(Path(self.tmp.name)/"db.sqlite3")
        self.tg=Telegram()
        self.ai=AI()
        self.coach=bot.Bot(self.db,self.tg,self.ai,"sample-pair-code",ZoneInfo("Asia/Krasnoyarsk"),5_000_000)
    def tearDown(self):
        self.db.cx.close()
        self.tmp.cleanup()
    def pair(self):
        self.coach.handle(update("/start sample-pair-code"))
    def click(self,text):
        self.coach.handle(update(text))
    def buttons(self):
        markup=self.tg.sent[-1][2]
        return [b["text"] for r in markup["keyboard"] for b in r]
    def test_owner_gate(self):
        self.coach.handle(update("/menu",456))
        self.coach.handle(update("/start sample-pair-code",456,"group"))
        self.assertEqual(self.tg.sent,[])
        self.pair()
        self.coach.handle(update("⚖️ Записать вес",456))
        self.assertEqual(len(self.tg.sent),1)
        self.assertEqual(self.db.get("menu_pending"),"")
        self.assertIn("🏋️ Тренировки",self.buttons())
    def test_menu_navigation(self):
        self.pair()
        self.click("🏋️ Тренировки")
        self.assertIn("📋 Мой план",self.buttons())
        self.click(BACK)
        self.assertIn("🍽 Питание",self.buttons())
        self.click("/menu")
        self.assertEqual(self.ai.calls,0)
    def test_weight_flow(self):
        self.pair()
        self.click("📊 Прогресс")
        self.click("⚖️ Записать вес")
        self.assertIn(CANCEL,self.buttons())
        self.click("82.4")
        self.assertEqual(self.db.recent(1)[0]["value"],"82.4")
        self.assertIn("📈 Статистика",self.buttons())
        self.assertEqual(self.ai.calls,0)
    def test_cancel_and_expiry(self):
        self.pair(); self.click("🍽 Записать приём пищи"); self.click(CANCEL)
        self.assertEqual(self.db.recent(),[])
        self.click("🍽 Записать приём пищи")
        self.db.set("menu_deadline","1")
        self.click("Омлет")
        self.assertEqual(self.db.recent(),[])
        self.assertEqual(self.ai.calls,0)
        self.assertIn("истекло",self.tg.sent[-1][1])
    def test_food_and_training(self):
        self.pair(); self.click("🍽 Записать приём пищи"); self.click("Омлет")
        self.click("✍️ Записать тренировку"); self.click("Жим 3×8")
        self.assertEqual([x["kind"] for x in self.db.recent()],["workout","food"])
        self.assertEqual(self.ai.calls,0)
    def test_profile_and_reminders(self):
        self.pair(); self.click("✏️ Изменить анкету"); self.click("Возраст 30, зал")
        self.assertEqual(self.db.get("profile"),"Возраст 30, зал")
        self.click("➕ Добавить напоминание"); self.click("каждый 19:00 Тренировка")
        self.assertEqual(len(self.db.reminders()),1)
        self.click("🗑 Удалить напоминание")
        self.assertIn("#1",self.tg.sent[-1][1]); self.click("1")
        self.assertEqual(self.db.reminders(),[])
        self.assertEqual(self.ai.calls,0)
    def test_ai_and_budget(self):
        self.pair(); self.click("💬 Спросить тренера"); self.click("Как прогрессировать?")
        self.assertEqual(self.ai.calls,1)
        self.click("💳 Расходы API")
        self.assertEqual(self.ai.calls,1)
        self.click("🔍 Анализ прогресса (ИИ)")
        self.assertEqual(self.ai.calls,2)
    def test_slash_command_overrides_pending(self):
        self.pair(); self.click("✍️ Записать тренировку"); self.click("/weight 80")
        self.assertEqual(self.db.recent(1)[0]["kind"],"weight")
        self.assertEqual(self.db.get("menu_pending"),"")
    def test_gymup_compatibility(self):
        self.pair(); self.click("🏋️ Тренировки")
        has=self.db.cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gymup_workout'").fetchone()
        if has:
            self.assertIn("🔄 GymUp",self.buttons())
            self.click("🔄 GymUp"); self.click("📥 Статус GymUp")
            self.assertIn("GymUp:",self.tg.sent[-1][1])
        else:
            self.assertNotIn("🔄 GymUp",self.buttons())
            self.click("🔄 GymUp")
            self.assertIn("не подключён",self.tg.sent[-1][1])
        self.assertEqual(self.ai.calls,0)
    def test_markup_shape(self):
        tg=bot.Telegram("fake")
        with patch.object(tg,"call") as call:
            tg.send(123,"a"*3501,reply_markup={"keyboard":[[{"text":"hello"}]]})
            self.assertEqual(call.call_count,2)
            self.assertNotIn("reply_markup",call.call_args_list[0].args[1])
            self.assertIn("reply_markup",call.call_args_list[1].args[1])
    def test_reminder_no_paid_calls(self):
        self.pair(); self.click("➕ Добавить напоминание"); self.click("каждый 19:00 Тренировка")
        self.coach.due(dt.datetime(2026,12,28,19,0,tzinfo=self.coach.zone))
        self.assertIn("⏰ Тренировка",self.tg.sent[-1][1])
        self.assertEqual(self.ai.calls,0)
if __name__=="__main__": unittest.main()
