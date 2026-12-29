import datetime as dt
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import patch
import bot

class MockTelegram:
    def __init__(self): self.sent=[]
    def send(self,chat,text,reply_markup=None): self.sent.append((chat,text))

class MockAI:
    model="gpt-6.1-terra"
    def __init__(self): self.calls=0
    def answer(self,prompt,**kwargs):
        self.calls+=1
        return "Тестовый ответ", {"input_tokens":1000,"output_tokens":500}

def msg(text, uid=123, chat_type="private"):
    return {"message":{"text":text,"chat":{"type":chat_type,"id":uid},"from":{"id":uid}}}

class FitnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"db.sqlite3"
        self.db=bot.DB(self.path)
        self.tg=MockTelegram()
        self.ai=MockAI()
        self.zone=ZoneInfo("Asia/Krasnoyarsk")
        self.coach=bot.Bot(self.db,self.tg,self.ai,"test-code-very-private-12345",self.zone,5_000_000)
    def tearDown(self):
        self.db.cx.close()
        self.tmp.cleanup()
    def pair(self):
        self.coach.handle(msg("/start test-code-very-private-12345"))
    def test_owner_only(self):
        self.coach.handle(msg("/start неверно",456))
        self.coach.handle(msg("/start test-code-very-private-12345",456,"group"))
        self.coach.handle(msg("Привет",456))
        self.assertEqual(self.tg.sent,[])
        self.pair()
        self.coach.handle(msg("/start test-code-very-private-12345",456))
        self.coach.handle(msg("Вопрос",456))
        self.assertEqual(self.db.get("owner"),"123")
        self.assertEqual(self.ai.calls,0)
        self.assertEqual(len(self.tg.sent),1)
    def test_free_commands(self):
        self.pair()
        for command in ["/profile Возраст 30, зал", "/weight 83.2","/weight 82.4",
                        "/food Омлет","/workout Присед 3x8","/stats","/budget"]:
            self.coach.handle(msg(command))
        self.assertEqual(self.ai.calls,0)
        self.assertEqual(len(self.db.recent()),4)
        self.assertIn("-0.8",self.tg.sent[-2][1])
    def test_plan_and_usage(self):
        self.pair()
        self.coach.handle(msg("/plan"))
        self.assertEqual(self.ai.calls,0)
        self.coach.handle(msg("/profile Цель и возраст: 30, зал"))
        self.coach.handle(msg("/plan"))
        self.assertEqual(self.ai.calls,1)
        self.assertEqual(self.db.get("plan"),"Тестовый ответ")
        self.assertEqual(self.db.spent(bot.budget_month()),3500)
        self.coach.handle(msg("/plan show"))
        self.assertEqual(self.ai.calls,1)
        self.coach.handle(msg("Совет"))
        self.assertEqual(len(self.db.history()),4)
    def test_budget(self):
        self.pair()
        self.coach.cap=10
        self.coach.handle(msg("Совет"))
        self.assertEqual(self.ai.calls,0)
        self.assertIn("лимит",self.tg.sent[-1][1])
    def test_timeout_keeps_reserve(self):
        self.pair()
        with self.assertLogs("fitness-coach", level="WARNING"), patch.object(self.ai,"answer",side_effect=bot.APIError()):
            self.coach.handle(msg("Совет"))
        self.assertGreater(self.db.spent(bot.budget_month()),0)
    def test_reminders_persistent(self):
        self.pair()
        self.coach.handle(msg("/remind пн,ср,пт 19:00 Тренировка"))
        due=dt.datetime(2026,12,28,19,0,tzinfo=self.zone)
        count=len(self.tg.sent)
        self.coach.due(due)
        self.coach.due(due+dt.timedelta(minutes=1))
        self.assertEqual(len(self.tg.sent),count+1)
        another=bot.DB(self.path)
        try:
            self.assertEqual(another.get("owner"),"123")
            self.assertEqual(another.reminders()[0]["last_sent"],"2026-12-28")
            second=bot.Bot(another,self.tg,self.ai,self.coach.pair,self.zone,5_000_000)
            second.due(due+dt.timedelta(minutes=2))
            self.assertEqual(len(self.tg.sent),count+1)
        finally: another.cx.close()
        self.coach.handle(msg("/delremind 1"))
        self.assertEqual(self.db.reminders(),[])
    def test_forget(self):
        self.pair()
        self.coach.handle(msg("/profile Test"))
        self.coach.handle(msg("/weight 80"))
        self.coach.handle(msg("Вопрос"))
        self.coach.handle(msg("/forget"))
        self.assertTrue(self.db.get("profile"))
        self.coach.handle(msg("/forget confirm"))
        self.assertEqual(self.db.get("profile"),"")
        self.assertEqual(self.db.history(),[])
        self.assertEqual(self.db.recent(),[])
        self.assertEqual(self.db.get("owner"),"123")
        self.assertGreater(self.db.spent(bot.budget_month()),0)
    def test_http_request_shape(self):
        client=bot.OpenAI("fake-key","gpt-6.1-terra")
        with patch("bot.req",return_value={
            "status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"ok"}]}],
            "usage":{"input_tokens":1,"output_tokens":1}}) as req:
            answer,usage=client.answer("question")
        self.assertEqual(answer,"ok")
        url,data,headers=req.call_args.args
        self.assertEqual(url,"https://api.openai.com/v1/responses")
        self.assertEqual(data["model"],"gpt-6.1-terra")
        self.assertFalse(data["store"])
        self.assertEqual(headers["Authorization"],"Bearer fake-key")

if __name__=="__main__":
    unittest.main()
