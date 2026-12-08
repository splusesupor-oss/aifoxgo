"""سفارش ربات رایگان برای Bot API سروش پلاس (long polling)."""
import html
import logging
import os
import re
import sqlite3
import time
from urllib.parse import urlsplit

import requests

LOG = logging.getLogger('orders')
RULES = '''📋 قوانین استفاده از ربات رایگان

1- بستن دسترسی برای ربات

هر دسترسی مخصوصاً ارسال پیام یا ریم کردن عضوها باعث هیچ شدن اشتراک و خاموش شدن ربات خواهد شد.

2- فعال بودن یا ادمین بودن هر رباتی قبل از فعال‌سازی روباه در گروه باعث هیچ شدن اشتراک و خاموشی ربات می‌شود. خواهشاً قبل از فعال‌سازی هر رباتی در گروه هست اخراج کنید.

3- ارسال هرگونه محتوای ضد قوانین ربات سروش پلاس و سیاسی جمهوری اسلامی ایران باعث اخطار اولیه، خاموشی ربات یا گزارش شما به پشتیبانی می‌شود.'''
ABOUT = '''این نسخه از ربات محدودیت‌هایی دارد و قابلیت‌های پیشرفته نسخه‌های اشتراکی را ندارد. خیلی از دستورات به دلیل هزینه‌ها خاموش شدند تا بتوانید رایگان استفاده کنید.

ربات‌های اشتراکی سوپر بات و پیشرفته‌ترین ربات‌های ایرانی هستند که تا الان ساخته شدند و نسخه رایگان در همان محدوده اما رایگان ساخته شده است.'''
MENU = {'keyboard': [[{'text': 'سفارش ربات رایگان'}, {'text': 'پیگیری سفارش'}], [{'text': 'کانال اصلی'}, {'text': 'ربات های اشتراکی'}], [{'text': 'درباره ربات رایگان'}]], 'resize_keyboard': True}
RULES_KEYBOARD = {'inline_keyboard': [[{'text': 'تایید قوانین', 'callback_data': 'rules:yes'}, {'text': 'لغو', 'callback_data': 'rules:no'}]]}
DAYS = (5, 8, 14, 20)
DAYS_KEYBOARD = {'inline_keyboard': [[{'text': f'{day} روزه رایگان', 'callback_data': f'days:{day}'}] for day in DAYS]}
STATUS = {'pending': 'در حال انتظار', 'approved': 'تایید شده', 'rejected': 'رد شده'}


def bold(value):
    return '<b>' + html.escape(str(value)) + '</b>'


def is_group_link(value):
    try:
        parts = urlsplit(value.strip())
        return parts.scheme == 'https' and parts.hostname in ('splus.ir', 'www.splus.ir') and bool(parts.path.strip('/')) and not parts.username and not parts.password
    except ValueError:
        return False


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, accepted INTEGER NOT NULL DEFAULT 0, stage TEXT, group_link TEXT, contact TEXT, username TEXT);
        CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, chat_id INTEGER NOT NULL, group_link TEXT NOT NULL, contact TEXT NOT NULL, days INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending', notified INTEGER NOT NULL DEFAULT 0, owner_message_id INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        ''')
        self.db.commit()

    def user(self, uid, chat, username=None):
        with self.db:
            self.db.execute('INSERT INTO users(user_id,chat_id,username) VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET chat_id=excluded.chat_id, username=excluded.username', (uid, chat, username))
        return self.get_user(uid)

    def get_user(self, uid):
        return self.db.execute('SELECT * FROM users WHERE user_id=?', (uid,)).fetchone()

    def update(self, uid, **values):
        allowed = {'accepted', 'stage', 'group_link', 'contact'}
        if not values or not set(values) <= allowed:
            raise ValueError('invalid user fields')
        with self.db:
            self.db.execute('UPDATE users SET '+','.join(k+'=?' for k in values)+' WHERE user_id=?', (*values.values(), uid))

    def create_order(self, uid, days):
        # The transition and insert are atomic; duplicate clicks cannot create duplicates.
        with self.db:
            row = self.get_user(uid)
            if not row or not row['accepted'] or row['stage'] != 'days' or days not in DAYS:
                return None
            cursor = self.db.execute('INSERT INTO orders(user_id,chat_id,group_link,contact,days) VALUES (?,?,?,?,?)', (uid, row['chat_id'], row['group_link'], row['contact'], days))
            self.db.execute('UPDATE users SET stage=NULL,group_link=NULL,contact=NULL WHERE user_id=?', (uid,))
            return cursor.lastrowid

    def order(self, oid):
        return self.db.execute('SELECT * FROM orders WHERE id=?', (oid,)).fetchone()

    def decide(self, oid, state):
        if state not in ('approved', 'rejected'):
            return False
        with self.db:
            result = self.db.execute("UPDATE orders SET status=? WHERE id=? AND status='pending'", (state, oid))
            return result.rowcount == 1

    def offset(self):
        row = self.db.execute("SELECT value FROM meta WHERE key='offset'").fetchone()
        return int(row['value']) if row else 0

    def set_offset(self, value):
        with self.db:
            self.db.execute("INSERT INTO meta VALUES ('offset',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(value),))


class Api:
    def __init__(self, token):
        self.url = 'https://api.splus.ir/bot' + token + '/'
        self.session = requests.Session()

    def call(self, method, **payload):
        try:
            res = self.session.post(self.url + method, json=payload, timeout=40)
            data = res.json()
            if not res.ok or not data.get('ok'):
                raise RuntimeError(f'{method} rejected (HTTP {res.status_code})')
            return data.get('result')
        except (requests.RequestException, ValueError):
            # Exception strings can contain a token-bearing URL; do not log them.
            raise RuntimeError(f'{method} connection failed') from None

    def send(self, chat, text, markup=None):
        payload = dict(chat_id=chat, text=bold(text), parse_mode='HTML')
        if markup is not None:
            payload['reply_markup'] = markup
        return self.call('sendMessage', **payload)


def order_text(order):
    return (f"🎫 | سفارش رایگان #{order['id']}\n\n🔸لینک گروه : {order['group_link']}\n\n"
            f"🔸یوزنیم / شماره تلفن : {order['contact']}\n\n🔸تعداد روز اشتراک : {order['days']} روز")


def approval_markup(order):
    if order['status'] == 'pending':
        buttons = [{'text': 'تایید', 'callback_data': f"order:{order['id']}:yes"}, {'text': 'رد', 'callback_data': f"order:{order['id']}:no"}]
    else:
        buttons = [{'text': 'تایید' if order['status'] == 'approved' else 'رد', 'callback_data': f"done:{order['id']}:x"}]
    return {'inline_keyboard': [buttons]}


class Bot:
    def __init__(self, api, store, owner):
        self.api, self.store, self.owner = api, store, int(owner)

    def notify_pending(self):
        rows = self.store.db.execute('SELECT * FROM orders WHERE notified=0 ORDER BY id LIMIT 10').fetchall()
        for order in rows:
            try:
                sent = self.api.send(self.owner, order_text(order), approval_markup(order))
                mid = sent.get('message_id') if isinstance(sent, dict) else None
                if not mid:
                    raise RuntimeError('owner message id missing')
                with self.store.db:
                    self.store.db.execute('UPDATE orders SET notified=1,owner_message_id=? WHERE id=?', (mid, order['id']))
            except Exception:
                LOG.warning('ارسال سفارش به مالک ناموفق بود؛ دوباره تلاش می‌شود.')
                break

    def message(self, msg):
        chat, user = msg.get('chat') or {}, msg.get('from') or {}
        if chat.get('type') != 'private' or not isinstance(user.get('id'), int) or not isinstance(chat.get('id'), int):
            return
        uid, cid = user['id'], chat['id']
        username = user.get('username')
        row = self.store.user(uid, cid, username)
        text = (msg.get('text') or '').strip()
        if text.split(' ', 1)[0].split('@', 1)[0] == '/start':
            self.store.update(uid, accepted=0, stage=None, group_link=None, contact=None)
            self.api.send(cid, RULES, RULES_KEYBOARD)
            return
        if not row['accepted']:
            self.api.send(cid, 'ابتدا قوانین را تایید کنید.', RULES_KEYBOARD)
            return
        if text == 'سفارش ربات رایگان':
            self.store.update(uid, stage='link', group_link=None, contact=None)
            self.api.send(cid, 'لینک گروه خود را ارسال کنید. لینک باید با https://splus.ir/ شروع شود.', MENU)
        elif text == 'پیگیری سفارش':
            orders = self.store.db.execute('SELECT id,status,days FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 20', (uid,)).fetchall()
            result = '\n'.join(f"#{o['id']} | {o['days']} روز | {STATUS[o['status']]}" for o in orders) or 'هنوز سفارشی ثبت نکرده‌اید.'
            self.api.send(cid, '🎫 پیگیری سفارش\n\n' + result, MENU)
        elif text == 'کانال اصلی':
            self.api.send(cid, '@ai_fox', MENU)
        elif text == 'ربات های اشتراکی':
            self.api.send(cid, 'ربات های اشتراکی\n\n🎫 @fox_bot\n\n🎫 @bot_fox\n\nربات خرید\n\n💌 @foxpol_bot', MENU)
        elif text == 'درباره ربات رایگان':
            self.api.send(cid, ABOUT, MENU)
        elif row['stage'] == 'link':
            if not is_group_link(text):
                self.api.send(cid, 'لینک معتبر سروش پلاس را با https://splus.ir/ ارسال کنید.', MENU)
                return
            if username:
                self.store.update(uid, stage='days', group_link=text, contact='@' + username.lstrip('@'))
                self.api.send(cid, 'تعداد روز اشتراک رایگان را انتخاب کنید:', DAYS_KEYBOARD)
            else:
                self.store.update(uid, stage='contact', group_link=text)
                self.api.send(cid, 'یوزرنیم یا شماره تلفن خود را ارسال کنید تا مالک بتواند با شما تماس بگیرد.', MENU)
        elif row['stage'] == 'contact':
            if not (re.fullmatch(r'@[A-Za-z0-9_]{3,32}', text) or re.fullmatch(r'\+?[0-9۰-۹٠-٩\- ]{7,20}', text)):
                self.api.send(cid, 'یوزرنیم با @ یا شماره تلفن معتبر وارد کنید.', MENU)
                return
            self.store.update(uid, stage='days', contact=text)
            self.api.send(cid, 'تعداد روز اشتراک رایگان را انتخاب کنید:', DAYS_KEYBOARD)
        else:
            self.api.send(cid, 'یکی از گزینه‌های منو را انتخاب کنید.', MENU)

    def callback(self, cb):
        user, message = cb.get('from') or {}, cb.get('message') or {}
        chat = message.get('chat') or {}
        uid, cid = user.get('id'), chat.get('id')
        if not isinstance(uid, int) or not isinstance(cid, int) or chat.get('type') != 'private':
            self.answer(cb, 'درخواست نامعتبر است.')
            return
        data = cb.get('data') or ''
        if data in ('rules:yes', 'rules:no'):
            if uid != cid:
                self.answer(cb, 'درخواست نامعتبر است.')
                return
            self.store.user(uid, cid, user.get('username'))
            self.store.update(uid, accepted=int(data == 'rules:yes'), stage=None)
            self.answer(cb, 'ثبت شد')
            self.api.send(cid, '✅ قوانین تایید شد. از منوی زیر انتخاب کنید.' if data == 'rules:yes' else '❌ قوانین تایید نشد. برای شروع دوباره /start را بفرستید.', MENU if data == 'rules:yes' else {'remove_keyboard': True})
            return
        match = re.fullmatch(r'days:(5|8|14|20)', data)
        if match:
            if uid != cid:
                self.answer(cb, 'درخواست نامعتبر است.')
                return
            oid = self.store.create_order(uid, int(match.group(1)))
            self.answer(cb, 'سفارش ثبت شد' if oid else 'این انتخاب معتبر نیست یا قبلاً ثبت شده است.')
            if oid:
                self.api.send(cid, f'✅ سفارش #{oid} ثبت شد. وضعیت: در حال انتظار.', MENU)
                self.notify_pending()
            return
        match = re.fullmatch(r'order:(\d+):(yes|no)', data)
        if match:
            oid, choice = int(match.group(1)), match.group(2)
            order = self.store.order(oid)
            if uid != self.owner or cid != self.owner or not order or order['owner_message_id'] != message.get('message_id'):
                self.answer(cb, 'اجازه انجام این کار را ندارید.')
                return
            target = 'approved' if choice == 'yes' else 'rejected'
            changed = self.store.decide(oid, target)
            current = self.store.order(oid)
            self.answer(cb, 'ثبت شد' if changed else 'این سفارش قبلاً بررسی شده است.')
            self.api.call('editMessageReplyMarkup', chat_id=cid, message_id=message['message_id'], reply_markup=approval_markup(current))
            if changed:
                try:
                    self.api.send(current['chat_id'], f"🎫 سفارش #{oid} {STATUS[current['status']]}.", MENU)
                except Exception:
                    LOG.warning('ارسال وضعیت به کاربر ناموفق بود؛ وضعیت در پیگیری موجود است.')
            return
        self.answer(cb, 'این سفارش قبلاً بررسی شده است.')

    def answer(self, cb, text):
        if cb.get('id'):
            self.api.call('answerCallbackQuery', callback_query_id=cb['id'], text=text)

    def run(self):
        while True:
            try:
                self.notify_pending()
                updates = self.api.call('getUpdates', offset=self.store.offset(), timeout=25, allowed_updates=['message', 'callback_query']) or []
                for update in updates:
                    if 'message' in update:
                        self.message(update['message'])
                    elif 'callback_query' in update:
                        self.callback(update['callback_query'])
                    self.store.set_offset(int(update['update_id']) + 1)
            except Exception as error:
                # Do not include request URLs or token-bearing exception details.
                LOG.warning('خطا در ارتباط یا پردازش (%s). تلاش مجدد.', type(error).__name__)
                time.sleep(3)


def main():
    token = os.environ.get('BOT_TOKEN', '').strip()
    if not token:
        raise SystemExit('BOT_TOKEN را به صورت متغیر محیطی تنظیم کنید.')
    owner = int(os.environ.get('OWNER_ID', '71465693'))
    logging.basicConfig(level=logging.WARNING, format='%(levelname)s: %(message)s')
    Bot(Api(token), Store(os.environ.get('DATABASE_PATH', 'orders.sqlite3')), owner).run()


if __name__ == '__main__':
    main()
