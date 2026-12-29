"""Offline release checks and end-to-end GymUp units regression tests."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import auto_review
import bot
import install
import test_upgrade
import training_history as history
import updates
from test_menu import update


class UnitTests(unittest.TestCase):
    send = test_upgrade.UpgradeTests.send

    def setUp(self):
        test_upgrade.UpgradeTests.setUp(self)
        override=patch.object(updates,"VERSION","1.0.0")
        override.start()
        self.addCleanup(override.stop)
        self.addCleanup(self.coach.review_pool.shutdown)
        item={"duration_minutes":42,"date":"2026-03-02T18:00+07:00","name":"",
            "exercises":[{"id":999,"name":"Жим ногами","sets":[
                {"weight":10,"reps":10},{"weight":50,"reps":12},{"weight":80,"reps":12}]},
                {"id":171,"name":"Дорожка","sets":[{"time":15,"distance":2.5}]}]}
        self.db.cx.execute("INSERT INTO gymup_workout VALUES(1,1772449200000,1772451720000,?)",(bot.compact(item),))
        self.db.cx.commit()

    def test_labels_in_last_and_ai_payloads(self):
        last=self.send("/gymup last")
        self.assertIn("вес 50 кг · повт.: 12",last)
        self.assertIn("время 15 мин · дистанция 2,5 км",last)
        self.assertEqual(history.describe_set({"weight":0.0,"reps":8}),"вес 0 кг · повт.: 8")
        self.assertEqual(history.describe_set({"reps":9}),"повт.: 9")
        detail=history.report(self.db,self.zone)
        self.assertIn("50 кг, 12 повт.",str(detail))
        self.assertIn("15 мин, 2,5 км",str(detail))
        summary=bot.gymup_context(self.db,self.zone)
        row=self.db.cx.execute("SELECT * FROM gymup_workout").fetchone()
        review=json.loads(auto_review.payload(self.db,row,self.coach.now()))
        for part in (summary,detail,review):
            self.assertEqual(part["units"]["weight"],"кг")
            self.assertEqual(part["units"]["reps"],"повт.")
            self.assertEqual(part["units"]["time"],"мин")
            self.assertEqual(part["units"]["distance"],"км")

    def test_real_example_and_no_guessing(self):
        ambiguous="| Жим ногами | 10 × 10, один подход | 50 × 12 и 80 × 12 |"
        with patch.object(self.ai,"answer",return_value=(ambiguous,{})):
            reply=self.send("/analyze всё")
        for value in ("10 кг, 10 повт.","50 кг, 12 повт.","80 кг, 12 повт."):
            self.assertIn(value,reply)
        self.assertNotIn("×",reply)
        self.assertEqual(history.label_answer("3 × 10",[]),"3 × 10")
        self.assertEqual(history.label_answer("3 × 10 мин",[{"weight":3,"reps":10}]),"3 × 10 мин")

    def test_check_confirm_owner_and_pin(self):
        with patch("install.latest",return_value=("20.3.8","a"*64)) as check:
            self.coach.handle(update("/update",456))
            self.coach.handle(update("/update",123,"group"))
            self.assertFalse(check.called)
            self.assertIn("20.3.8",self.send("⬆️ Проверить обновления"))
            code=updates.pending(self.db)["code"]
            self.coach.handle(update("/update "+code,456))
            self.assertFalse((self.root/install.REQUEST).exists())
            self.send("⬆️ Установить "+code)
            self.assertEqual((self.root/install.REQUEST).read_text(),"20.3.8 "+"a"*64)
            self.assertIn("устарел",self.send("/update "+code))
            self.assertEqual(self.ai.calls,0)
        (self.root/install.RESULT).write_text("Установка завершена",encoding="utf-8")
        self.coach.due()
        self.assertEqual(self.tg.sent[-1][1],"Установка завершена")
        self.assertFalse((self.root/install.RESULT).exists())

    def test_cancel_expire_current_network(self):
        with patch("install.latest",return_value=("20.3.8","b"*64)):
            self.send("/update")
            code=updates.pending(self.db)["code"]
            self.send("/cancel")
            self.assertIn("устарел",self.send("/update "+code))
            self.send("/update")
            code=updates.pending(self.db)["code"]
            with patch("updates.time.time",return_value=10**11):
                self.assertIn("устарел",self.send("/update "+code))
        with patch("install.latest",return_value=(updates.VERSION,"a"*64)):
            self.assertIn("нет",self.send("/update"))
        with patch("install.latest",side_effect=TimeoutError):
            self.assertIn("Не удалось",self.send("/update"))
        self.assertFalse((self.root/install.REQUEST).exists())


class ReleaseTests(unittest.TestCase):
    def metadata(self):
        who={"id":install.OWNER_ID}
        repo={"owner":who,"full_name":install.REPO,"id":install.PROJECT_ID}
        asset={"name":install.ASSET,"state":"uploaded","uploader":who,"size":128,
               "browser_download_url":install.WEB+"/releases/download/v2.0.0/"+install.ASSET,
               "digest":"sha256:"+"a"*64}
        info={"author":who,"tag_name":"v2.0.0","draft":False,"prerelease":False,"assets":[asset]}
        return repo,info

    def test_discovery_pin_checks(self):
        repo,info=self.metadata()
        with patch("install.get",side_effect=[json.dumps(repo),json.dumps(info)]):
            self.assertEqual(install.latest(),("2.0.0","a"*64))
        for field,val in [("prerelease",True),("draft",True),("author",{"id":1}),("tag_name","v2/xx")]:
            with patch("install.get",side_effect=[json.dumps(repo),json.dumps({**info,field:val})]),self.assertRaises(ValueError):
                install.latest()
        info["assets"][0]["browser_download_url"]="https://example.com/fake"
        with patch("install.get",side_effect=[json.dumps(repo),json.dumps(info)]),self.assertRaises(ValueError):
            install.latest()
        with patch("install.get",return_value=json.dumps({**repo,"id":-1})),self.assertRaises(ValueError):
            install.latest()

    def test_safe_extract(self):
        data=io.BytesIO()
        with zipfile.ZipFile(data,"w") as archive:
            for name in install.RUNTIME+install.TESTS+install.DEPLOY:
                archive.writestr(name,"2.0.0" if name=="VERSION" else "payload")
            archive.writestr("../outside","bad")
        body=data.getvalue()
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/"test"
            root.mkdir()
            with self.assertRaises(ValueError):
                install.extract(body,root,"2.0.0","b"*64,runtime_only=True)
            self.assertFalse(list(root.iterdir()))
            install.extract(body,root,"2.0.0",hashlib.sha256(body).hexdigest(),runtime_only=True)
            self.assertFalse((root/"upgrade.sh").exists())
            self.assertFalse((root.parent/"outside").exists())
            self.assertTrue((root/"bot.py").exists())

    def test_changed_release_refused(self):
        with patch("install.receive",return_value=("2.0.0","a"*64)),patch("install.installed",return_value="1.0.0"), \
             patch("install.latest",return_value=("2.0.0","b"*64)),patch("install.subprocess.run") as run:
            with self.assertRaises(ValueError):
                install.apply_update()
            self.assertFalse(run.called)
        self.assertGreater(install.version("1.10.0"),install.version("1.2.0"))
