import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from garlicbot import autoresponse


class AutoResponseTests(unittest.TestCase):
    def test_queue_phrases(self):
        triggers = autoresponse.DEFAULTS["triggers"]
        self.assertTrue(autoresponse.matches("Garlic is downed, any other way?", triggers))
        self.assertTrue(autoresponse.matches("When is the FREE QUEUE coming back?", triggers))
        self.assertFalse(autoresponse.matches("I love garlic bread", triggers))

    def test_editable_triggers(self):
        self.assertFalse(autoresponse.matches("free queue", ["custom phrase"], False))
        self.assertFalse(autoresponse.matches("free queue", ["custom phrase"], True))
        self.assertTrue(autoresponse.matches("CUSTOM phrase!", ["custom phrase"]))

    def test_natural_questions(self):
        for text in ("is garlic down", "when is free going to be back up",
                     "when is free coming back", "is free working again",
                     "why is garlic not working", "when will free be available"):
            with self.subTest(text=text):
                self.assertTrue(autoresponse.matches(text, []))
        self.assertFalse(autoresponse.matches("free games are back", []))
        self.assertFalse(autoresponse.matches("is garlic down", [], False))
        self.assertTrue(autoresponse.matches("is garlic down", ["is garlic down"], False))

    def test_save_processing_questions(self):
        for text in ("bro why is the resigne and encrypt down",
                     "Does adding saves work without priority?",
                     "is resigning offline", "why is encryption not working",
                     "can i decrypt without paying", "save garage is down"):
            with self.subTest(text=text):
                self.assertTrue(autoresponse.matches(text, []))
        for text in ("did you revoke the non prio access of save garage", "how often can i use save garage and garlic save",
                     "if any one can sign here", "man its down",
                     "my internet is down", "priority mail without paying"):
            with self.subTest(text=text):
                self.assertFalse(autoresponse.matches(text, []))

    def test_short_free_questions(self):
        for text in ("free", "FREE?", "free ?"):
            self.assertIsNone(autoresponse.match_key(text, []))
        for text in ("eta for free ?", "any ETA for free", "free eta", "eta on the free queue"):
            self.assertEqual(autoresponse.match_key(text, []), "reopening")
        self.assertIsNone(autoresponse.match_key("free shipping", []))
        self.assertIsNone(autoresponse.match_key("eta for free games", []))
        self.assertIsNone(autoresponse.match_key("free", [], False))


class BusyChatTests(unittest.TestCase):
    def test_chat_examples(self):
        defaults = autoresponse.DEFAULTS
        for message, expected in (
            ("It's back up now", None),
            ("Garlic is on fire rn", None),
            ("for everyone asking when will free be back ask those messages in another channel", None),
            ("BRING BACK GTA6 GARLICSAVE FREE QUEUE", None),
            ("Open the queue for 1 minute", None),
            ("how do i buy the que bypass??", "priority"),
            ("Been encrypting for 10 mins and I have priority what's going on", "service"),
            ("where do I pay ion see it", None),
            ("i think its back", None),
        ):
            with self.subTest(message=message):
                self.assertEqual(autoresponse.match_key(message, defaults["triggers"]), expected)

    def test_billing_and_casual_chat(self):
        defaults = autoresponse.DEFAULTS
        for message in (
            "Money I have so paid all server (is a joke)",
            "i dont want refund, downtime is part of the scene, thats it it will run when it will run",
            "How are you going to pirate a paid service?",
            "I've already refunded one person just request it",
            "reduce the paid coldown on message please",
            "hellow brow hellow brow hellow brow",
            "Bro's doing allat for $5",
            "nah if we refunding 5 bucks are u even real",
            "same i cant even play rn all my data is gon its on my laptop",
            "mfs get priority before knowing how to use garlic",
            "I added a refund all button to the back end",
            "we all know onion wouldn't scam us",
            "where can i get a refund for priority?",
            "how do i get priority if i need a refund?",
        ):
            with self.subTest(message=message):
                self.assertIsNone(autoresponse.match_key(message, defaults["triggers"]))
        for message in ("how do i get priority?", "bro where can i buy priorty?", "how do i buy the que bypass??"):
            with self.subTest(message=message):
                self.assertEqual(autoresponse.match_key(message, defaults["triggers"]), "priority")

    def test_followup_requires_context(self):
        self.assertIsNone(autoresponse.followup_intent("where do i pay ion see it", None))
        self.assertEqual(autoresponse.followup_intent("where do i pay ion see it", "free"), "priority")
        self.assertEqual(autoresponse.followup_intent("is there a chance it gets fixed tmr or today?", "service"), "service")

    def test_channel_filters(self):
        message = SimpleNamespace(channel=SimpleNamespace(id=123, parent_id=456))
        settings = dict(autoresponse.DEFAULTS, allowed_channels=[456], excluded_channels=[])
        self.assertTrue(autoresponse.channel_allowed(message, settings))
        settings["excluded_channels"] = [123]
        self.assertFalse(autoresponse.channel_allowed(message, settings))


class EditorAccessTests(unittest.TestCase):
    def test_owner_and_delegated_access(self):
        owner = 123456789012345678
        editor = 234567890123456789
        with patch.dict(os.environ, {"GARLICBOT_PRIMARY_OWNER_ID": str(owner)}, clear=False):
            settings = dict(autoresponse.DEFAULTS)
            with patch.object(autoresponse, "load", return_value=settings), patch.object(autoresponse, "save"):
                interaction = SimpleNamespace(guild=None, user=SimpleNamespace(id=owner))
                self.assertTrue(autoresponse.editor_authorized(interaction, owner_only=True))
                interaction.user.id = editor
                self.assertFalse(autoresponse.editor_authorized(interaction))
                autoresponse.change_access(str(editor), True)
                self.assertTrue(autoresponse.editor_authorized(interaction))
                self.assertFalse(autoresponse.editor_authorized(interaction, owner_only=True))
                self.assertFalse(autoresponse.editor_authorized(interaction, actor=owner))
                interaction.guild = object()
                self.assertFalse(autoresponse.editor_authorized(interaction))
                interaction.guild = None
                autoresponse.change_access(str(editor), False)
                self.assertFalse(autoresponse.editor_authorized(interaction))
                with self.assertRaises(ValueError):
                    autoresponse.change_access(str(owner), False)
                with self.assertRaises(ValueError):
                    autoresponse.edit_setting("editor_ids", str(editor))
                with self.assertRaises(ValueError):
                    autoresponse.reset_setting("editor_ids")


class PaymentIntentTests(unittest.TestCase):
    def test_payment_questions(self):
        triggers = autoresponse.DEFAULTS["triggers"]
        for message in ("How to upgrade to 5$", "How do I upgrade to $5?",
                        "Where do I pay the 5 dollars?", "How do I get the paid queue?",
                        "How to buy fast access?", "How do I skip the free queue?",
                        "Where can I buy the $5 upgrade?"):
            with self.subTest(message=message):
                self.assertEqual(autoresponse.match_key(message, triggers), "priority")
        for message in ("I cant buy because from another country, and free dont work When start working???",
                        "I can't afford Priority, when will free reopen?",
                        "Payment was declined, when is free back?"):
            with self.subTest(message=message):
                self.assertEqual(autoresponse.match_key(message, triggers), "payment")
        for message in ("Bro's doing allat for $5", "I can't buy Priority", "I paid $5"):
            with self.subTest(message=message):
                self.assertIsNone(autoresponse.match_key(message, triggers))


class FreeQueueConversationTests(unittest.TestCase):
    def test_casual_queue_statements(self):
        triggers = autoresponse.DEFAULTS["triggers"]
        for message in ("Free queue is basically a food bank in Africa",
                        "Free queue is like a lottery",
                        "I love the free queue",
                        "Everyone keeps talking about the free queue",
                        "The free queue is a joke",
                        "Free queue makes me laugh"):
            with self.subTest(message=message):
                self.assertIsNone(autoresponse.match_key(message, triggers))

    def test_real_queue_requests(self):
        triggers = autoresponse.DEFAULTS["triggers"]
        self.assertIsNone(autoresponse.match_key("free", triggers))
        self.assertIsNone(autoresponse.match_key("free queue", triggers))
        for message in ("is free up", "is the free queue open",
                        "when will free come back", "free queue not working",
                        "can i decrypt for free", "any eta for the free queue"):
            with self.subTest(message=message):
                self.assertIsNotNone(autoresponse.match_key(message, triggers))


class InformalQueueIntentTests(unittest.TestCase):
    def test_informal_purchase_and_naming_chat(self):
        triggers = autoresponse.DEFAULTS["triggers"]
        self.assertEqual(autoresponse.match_key("how tf i get priority q", triggers), "priority")
        self.assertEqual(autoresponse.match_key("how the hell do i get priority", triggers), "priority")
        self.assertIsNone(autoresponse.match_key("Free can be free queue pls", triggers))
        self.assertIsNone(autoresponse.match_key("rename the free queue please", triggers))


class QueueDemandTests(unittest.TestCase):
    def test_reopening_demands_are_not_support_requests(self):
        triggers = autoresponse.DEFAULTS["triggers"]
        for message in ("Stop being weird n open free back up before it become a problem",
                        "open free queue back up", "please open free back up"):
            with self.subTest(message=message):
                self.assertIsNone(autoresponse.match_key(message, triggers))
        self.assertEqual(autoresponse.match_key("when will you open free back up?", triggers), "reopening")


class QueueDiscussionTests(unittest.TestCase):
    def test_speculation_is_not_a_queue_request(self):
        triggers = autoresponse.DEFAULTS["triggers"]
        for message in ("Idk if the free queue is re-opening", "I think the free queue is closed",
                        "Not sure when the free queue will reopen"):
            with self.subTest(message=message):
                self.assertIsNone(autoresponse.match_key(message, triggers))
        self.assertEqual(autoresponse.match_key("someone have a idea when free queue come back pls?", triggers), "reopening")


class PriorityAvailabilityTests(unittest.TestCase):
    def test_priority_status_questions(self):
        for message in ("is priority queue also suspended", "is prio down?", "is priority still available?"):
            with self.subTest(message=message):
                self.assertEqual(autoresponse.match_key(message, autoresponse.DEFAULTS["triggers"]), "priority_status")
        self.assertEqual(autoresponse.match_key("how do i get priority?", autoresponse.DEFAULTS["triggers"]), "priority")
