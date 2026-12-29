"""Small persistent Telegram reply-keyboard controller, no network/AI calls."""
from dataclasses import dataclass
import time
import re
import gymup_sync
import updates
from training_history import GUIDE

BACK="🏠 Главное меню"
CANCEL="❌ Отмена"
MAIN="Главное меню. Выбери действие или просто напиши вопрос тренеру."
SCREENS={
    "main":[["🏋️ Тренировки","🍽 Питание"],["📊 Прогресс","👤 Анкета"],
            ["⏰ Напоминания","💬 Спросить тренера"],["💳 Расходы API","ℹ️ Помощь"],
            ["⬆️ Проверить обновления"]],
    "training":[["📋 Мой план","🤖 Составить план (ИИ)"],["✍️ Записать тренировку"]],
    "nutrition":[["🍽 Записать приём пищи"],["💡 Совет по питанию (ИИ)"]],
    "progress":[["⚖️ Записать вес","📈 Статистика"],["🔍 Анализ прогресса (ИИ)"],
                ["📅 Анализ за период (ИИ)","📚 Вся история (ИИ)"]],
    "profile":[["👤 Моя анкета","✏️ Изменить анкету"],["💬 Забыть диалог"]],
    "reminders":[["📅 Мои напоминания","➕ Добавить напоминание"],["🗑 Удалить напоминание"]],
    "gymup":[["🔄 Синхронизировать сейчас"],["📥 Статус GymUp","🏁 Последняя тренировка"],
             ["🤖 Авторазбор"],
             ["👁 Что видит ИИ","📅 Анализ за период (ИИ)"],["📚 Вся история (ИИ)"],
             ["⏸ Пауза импорта","▶️ Возобновить импорт"],
             ["🔎 Сверить с Диском","🧹 Очистить GymUp"]],
    "auto":[["🟢 Включить авторазбор","⚪ Выключить авторазбор"],
            ["📌 Последний разбор"],["🏋️ Разобрать последнее занятие (ИИ)"],["🔄 GymUp"]],
}
NAV={
    "🏋️ Тренировки":("training","Тренировки: запиши занятие или посмотри план."),
    "🍽 Питание":("nutrition","Питание: запиши приём пищи или задай вопрос."),
    "📊 Прогресс":("progress","Прогресс: вес, дневник и анализ."),
    "👤 Анкета":("profile","Анкета для индивидуальных рекомендаций."),
    "⏰ Напоминания":("reminders","Напоминания; отправляются по часовому поясу бота."),
    "🔄 GymUp":("gymup","Автоматический импорт тренировок из GymUp."),
}
COMMAND={
    "⬆️ Проверить обновления":"/update",
    "📋 Мой план":"/plan show",
    "🤖 Составить план (ИИ)":"/plan",
    "📈 Статистика":"/stats",
    "👤 Моя анкета":"/profile",
    "📅 Мои напоминания":"/reminders",
    "💳 Расходы API":"/budget",
    "ℹ️ Помощь":"/help",
    "📥 Статус GymUp":"/gymup",
    "🔄 Синхронизировать сейчас":"/gymup sync",
    "🟢 Включить авторазбор":"/auto on",
    "⚪ Выключить авторазбор":"/auto off",
    "📌 Последний разбор":"/auto last",
    "🏋️ Разобрать последнее занятие (ИИ)":"/review",
    "👁 Что видит ИИ":"/gymup context",
    "📚 Вся история (ИИ)":"/analyze всё",
    "🔎 Сверить с Диском":"/gymup reconcile",
    "🧹 Очистить GymUp":"/gymup clear",
    "💬 Забыть диалог":"/memory",
    "🏁 Последняя тренировка":"/gymup last",
    "⏸ Пауза импорта":"/gymup pause",
    "▶️ Возобновить импорт":"/gymup resume",
    "🔍 Анализ прогресса (ИИ)":"Проанализируй доступную динамику тренировок и веса. Отметь, каких данных не хватает, и предложи следующий шаг.",
}
INPUT={
    "📅 Анализ за период (ИИ)":("analyze",GUIDE+" Анализ использует бюджет OpenAI."),
    "✍️ Записать тренировку":("workout","Опиши тренировку, например: тяга 14 кг 3×8. Или нажми «Отмена»."),
    "🍽 Записать приём пищи":("food","Напиши, что съел и, если знаешь, количество. Например: омлет из 3 яиц, хлеб 60 г."),
    "⚖️ Записать вес":("weight","Введи вес в кг, например 82.4."),
    "✏️ Изменить анкету":("profile","Напиши новую анкету целиком: возраст, пол, рост, вес, цель, опыт, оборудование, расписание, ограничения. Она заменит предыдущую."),
    "➕ Добавить напоминание":("remind","Введи дни, время и текст. Например: пн,ср,пт 19:00 Тренировка\nИли: каждый 08:00 Взвешивание"),
    "🗑 Удалить напоминание":("delremind","Введи номер напоминания из списка, например 1."),
    "💡 Совет по питанию (ИИ)":("question","Напиши вопрос о питании. Ответ тренера использует OpenAI API."),
    "💬 Спросить тренера":("question","Напиши вопрос тренеру обычным сообщением. Ответ использует OpenAI API."),
}
GYMUP_BUTTONS={"🔄 GymUp", *(button for key in ("gymup","auto") for row in SCREENS[key] for button in row)}
PENDING_CODES={value[0] for value in INPUT.values()}

@dataclass(frozen=True)
class Decision:
    command: str|None=None
    reply: str|None=None

class Menu:
    def __init__(self,db):
        self.db=db
    def has_gymup(self):
        return bool(self.db.cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gymup_workout'").fetchone())
    def screen(self):
        screen=self.db.get("menu_screen","main")
        if screen not in SCREENS or (screen=="gymup" and not self.has_gymup()):
            return "main"
        return screen
    def clear_pending(self):
        self.db.set("menu_pending","")
        self.db.set("menu_deadline","")
    def start_input(self,code):
        self.db.set("menu_pending",code)
        self.db.set("menu_deadline",str(int(time.time())+900))
    def keyboard(self):
        pending=self.db.get("menu_pending")
        offer=gymup_sync.current_offer(self.db.cx)
        update=updates.pending(self.db)
        if update:
            rows=[["⬆️ Установить "+update["code"]],[CANCEL]]
            placeholder="Установить обновление или отменить"
            persistent=False
        elif offer:
            rows=[["✅ Подтверждаю "+offer["code"]],[CANCEL]]
            placeholder="Подтверди удаление или отмени"
            persistent=False
        elif pending in PENDING_CODES:
            rows=[[CANCEL,BACK]]
            placeholder="Введи данные или отмени"
            persistent=False  # phone keyboard is readily available for text input
        else:
            screen=self.screen()
            rows=[row[:] for row in SCREENS[screen]]
            if screen in ("training","progress") and self.has_gymup():
                rows.append(["🔄 GymUp"])
            if screen!="main":
                rows.append([BACK])
            placeholder="Выбери действие или напиши вопрос"
            persistent=True
        return {"keyboard":[[{"text":b} for b in row] for row in rows],
                "resize_keyboard":True,"is_persistent":persistent,"one_time_keyboard":False,
                "input_field_placeholder":placeholder}
    def route(self,text):
        # Called ONLY after the original private-chat & owner checks.
        head=text.partition(" ")[0].split("@",1)[0].lower()
        install_code=re.fullmatch(r"⬆️ Установить (\d{6})",text)
        if install_code:
            self.clear_pending()
            return Decision(command="/update "+install_code[1])
        if head!="/update" and self.db.get("update_proposal"):
            self.db.set("update_proposal","")
            if text==CANCEL or head=="/cancel":
                self.clear_pending()
                return Decision(reply="Обновление отменено.")
        confirmation=re.fullmatch(r"✅ Подтверждаю (\d{6})",text)
        if confirmation:
            self.clear_pending()
            return Decision(command="/confirm "+confirmation[1])
        if head!="/confirm" and self.db.get("gymup_confirmation"):
            self.db.set("gymup_confirmation","")
            if text==CANCEL or head=="/cancel":
                self.clear_pending()
                return Decision(reply="Отменено. Ничего не удалено.")
        if text==BACK or head=="/menu":
            self.clear_pending()
            self.db.set("menu_screen","main")
            return Decision(reply=MAIN)
        if text==CANCEL or head=="/cancel":
            self.clear_pending()
            return Decision(reply="Ввод отменён. Ничего не записано.")
        if text in GYMUP_BUTTONS and not self.has_gymup():
            self.clear_pending()
            self.db.set("menu_screen","training")
            return Decision(reply="GymUp пока не подключён.")
        if text=="🤖 Авторазбор":
            self.clear_pending()
            self.db.set("menu_screen","auto")
            return Decision(command="/auto")
        if text in NAV:
            self.clear_pending()
            screen,reply=NAV[text]
            self.db.set("menu_screen",screen)
            return Decision(reply=reply)
        if text in COMMAND:
            self.clear_pending()
            return Decision(command=COMMAND[text])
        if text in INPUT:
            code,prompt=INPUT[text]
            self.start_input(code)
            if code=="delremind":
                reminders=self.db.reminders()
                if not reminders:
                    self.clear_pending()
                    return Decision(reply="Напоминаний нет.")
                prompt+="\n"+"\n".join(f'#{r["id"]} · {r["hm"]} · {r["message"]}' for r in reminders[:40])
            return Decision(reply=prompt)
        if text.startswith("/"):
            # Original slash commands remain available from every screen.
            self.clear_pending()
            if head=="/start": self.db.set("menu_screen","main")
            return Decision(command=text)
        pending=self.db.get("menu_pending")
        if pending in PENDING_CODES:
            try: deadline=int(self.db.get("menu_deadline","0"))
            except ValueError: deadline=0
            self.clear_pending()
            if time.time()>deadline:
                return Decision(reply="Время ввода истекло. Выбери действие заново; ничего не записано.")
            if pending=="question":
                return Decision(command=text)
            return Decision(command="/"+pending+" "+text)
        if pending:
            self.clear_pending()
        return Decision(command=text)
