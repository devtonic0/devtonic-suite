"""A message that cannot fit on disk must not erase the conversation or join unrelated turns."""
from types import SimpleNamespace as NS
import unittest

from devtonic_suite.project import ProjectError
from devtonic_suite.workspace_state import context_for, messages_for_disk, restore


_LIMIT = 240 * 1024
_ROUTE = {'provider': 'custom', 'model': 'demo'}


def pair(prompt, answer):
    return [{'who': 'user', 'text': prompt}, {'who': 'hermes', 'text': answer, **_ROUTE}]


def restored_chat(messages):
    item = dict(id=1, name='Chat', turn=3, ask=True, messages=messages, **_ROUTE)
    chat, _ = restore({'chat': {'active': 1, 'items': [item]}, 'view': {}})
    return NS(**chat['items'][0])


class AssistedHistoryTests(unittest.TestCase):
    def test_oversized_latest_reply_preserves_older_history_and_only_a_system_notice(self):
        prior = [*pair('Earlier', 'Visible'), {'who': 'user', 'text': 'Question'}]
        large = {'who': 'hermes', 'text': 'password=fixture ' + 'é' * (_LIMIT // 2), **_ROUTE}
        saved = messages_for_disk([*prior, large])
        self.assertEqual(len(saved), len(prior) + 1)
        self.assertEqual(saved[:-1], prior)
        notice = saved[-1]
        self.assertEqual(notice.keys(), {'who', 'text'})
        self.assertEqual(notice['who'], 'system')
        self.assertIn('omitted', notice['text'].lower())
        self.assertNotIn('fixture', str(saved))
        self.assertEqual(messages_for_disk(saved), saved)
        self.assertEqual(context_for(restored_chat(saved)), [('user', 'Earlier'), ('assistant', 'Visible')])
        with self.assertRaises(ProjectError):
            restored_chat([*prior, large])
        with self.assertRaises(ProjectError):
            restored_chat([*prior, dict(notice, activity=True)])

    def test_omitted_prompts_or_activity_cannot_pair_an_unanswered_prompt_with_a_later_reply(self):
        for who in ('user', 'system', 'hermes'):
            with self.subTest(who=who):
                pending, orphan = pair('Incomplete', 'Unrelated')
                large = {'who': who, 'text': 'a' * (_LIMIT + 1), 'activity': True}
                saved = messages_for_disk([pending, large, orphan, *pair('Next', 'Answer')])
                self.assertEqual(len(saved), 5)
                self.assertEqual(saved[1]['who'], 'system')
                self.assertNotIn('activity', saved[1])
                self.assertEqual(context_for(restored_chat(saved)), [('user', 'Next'), ('assistant', 'Answer')])

    def test_omissions_count_against_both_limits_and_an_exact_fit_is_not_omitted(self):
        exact = {'who': 'user', 'text': 'é' * (_LIMIT // 2)}
        large = {'who': 'user', 'text': exact['text'] + 'x'}
        earlier = [{'who': 'system', 'text': str(i)} for i in range(120)]
        self.assertEqual(messages_for_disk([*earlier, exact]), [exact])
        saved = messages_for_disk([*earlier, large])
        self.assertEqual(len(saved), 120)
        self.assertEqual(saved[:-1], earlier[1:])
        notice = saved[-1]
        room = _LIMIT - len(notice['text'].encode('utf-8'))
        fits = {'who': 'user', 'text': 'a' * room}
        self.assertEqual(messages_for_disk([*earlier, fits, large]), [fits, notice])
        self.assertEqual(messages_for_disk([*earlier, dict(fits, text='a' * (room + 1)), large]), [notice])

    def test_omissions_do_not_bypass_validation_of_retained_messages(self):
        large = {'who': 'user', 'text': 'a' * (_LIMIT + 1)}
        for invalid in ('password=fixture', 'bad\x00text', 'invalid\ud800'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                messages_for_disk([{'who': 'user', 'text': invalid}, large])
