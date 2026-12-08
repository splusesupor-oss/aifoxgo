import unittest
from bot import Bot, Store, is_group_link, approval_markup

OWNER = 71465693

class FakeApi:
    def __init__(self): self.sent, self.calls, self.next_id = [], [], 100
    def send(self, chat, text, markup=None):
        self.next_id += 1
        result = {'message_id': self.next_id}
        self.sent.append((chat, text, markup, result))
        return result
    def call(self, method, **data):
        self.calls.append((method, data))
        return True

class TestFlow(unittest.TestCase):
    def setUp(self):
        self.db = Store(':memory:')
        self.api = FakeApi()
        self.bot = Bot(self.api, self.db, OWNER)

    def msg(self, text, uid=42, username='customer'):
        self.bot.message({'chat': {'id': uid, 'type': 'private'}, 'from': {'id': uid, 'username': username}, 'text': text})

    def cb(self, data, uid=42, mid=10):
        self.bot.callback({'id': 'cb1', 'from': {'id': uid}, 'message': {'message_id': mid, 'chat': {'id': uid, 'type': 'private'}}, 'data': data})

    def test_complete_flow_and_owner_only(self):
        self.msg('/start')
        self.assertIn('قوانین', self.api.sent[-1][1])
        self.cb('rules:yes')
        self.msg('سفارش ربات رایگان')
        self.msg('https://splus.ir/example')
        self.cb('days:8')
        order = self.db.order(1)
        self.assertEqual((order['days'], order['status'], order['contact']), (8, 'pending', '@customer'))
        self.assertEqual(self.api.sent[-1][0], OWNER)
        owner_mid = order['owner_message_id']
        self.cb('days:8')
        self.assertIsNone(self.db.order(2))
        self.cb('order:1:yes', uid=42, mid=owner_mid)
        self.assertEqual(self.db.order(1)['status'], 'pending')
        self.cb('order:1:yes', uid=OWNER, mid=owner_mid)
        self.assertEqual(self.db.order(1)['status'], 'approved')
        self.assertEqual(len(approval_markup(self.db.order(1))['inline_keyboard'][0]), 1)
        self.cb('order:1:no', uid=OWNER, mid=owner_mid)
        self.assertEqual(self.db.order(1)['status'], 'approved')
        self.msg('پیگیری سفارش')
        self.assertIn('تایید شده', self.api.sent[-1][1])

    def test_no_username_and_rejection(self):
        self.msg('/start', username=None)
        self.cb('rules:yes')
        self.msg('سفارش ربات رایگان', username=None)
        self.msg('https://splus.ir/g/test', username=None)
        self.assertEqual(self.db.get_user(42)['stage'], 'contact')
        self.msg('+989123456789', username=None)
        self.cb('days:20')
        self.assertEqual(self.db.order(1)['contact'], '+989123456789')
        self.cb('order:1:no', uid=OWNER, mid=self.db.order(1)['owner_message_id'])
        self.assertEqual(self.db.order(1)['status'], 'rejected')
        self.assertEqual(approval_markup(self.db.order(1))['inline_keyboard'][0][0]['text'], 'رد')

    def test_decline_rules_and_validate_url(self):
        self.msg('/start')
        self.cb('rules:no')
        self.msg('سفارش ربات رایگان')
        self.assertEqual(self.db.get_user(42)['accepted'], 0)
        self.assertFalse(is_group_link('https://splus.ir.evil.example/a'))
        self.assertFalse(is_group_link('https://splus.ir/'))
        self.assertTrue(is_group_link('https://splus.ir/join/abc'))

    def test_owner_notification_retries(self):
        self.msg('/start'); self.cb('rules:yes'); self.msg('سفارش ربات رایگان'); self.msg('https://splus.ir/test')
        real = self.api.send
        def fail_owner(chat, text, markup=None):
            if chat == OWNER: raise RuntimeError('offline')
            return real(chat, text, markup)
        self.api.send = fail_owner
        self.cb('days:5')
        self.assertEqual(self.db.order(1)['notified'], 0)
        self.api.send = real
        self.bot.notify_pending()
        self.assertEqual(self.db.order(1)['notified'], 1)

if __name__ == '__main__': unittest.main()
