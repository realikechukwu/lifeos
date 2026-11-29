"""Tests for Ask chat history: titles, previews and search text, the history
list, past chats and search. No live network calls."""

from datetime import timedelta
import importlib
import json

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from assistant.agent.history import refresh_thread_index, summarise
from assistant.agent.loop import PROMPT_VERSION
from assistant.agent.web import close_thread
from assistant.agent.worker import claim_next_jobs, run_jobs
from assistant.tests.test_agent import FakeClient, reply, text, tool_use
from core.models import AgentMessage, AgentProposal, AgentThread, HouseholdMember, WebAccount
from web.tests.test_ask import FRAGMENT, WEB_ASK_SETTINGS

User = get_user_model()
PHOTO_DATA = "iVBORw0KGgoradiatorAAAAthermo"  # base64-safe letters that spell words a search could hit


def make_chat(user, role, *, turns, days_ago=0, closed=True, channel=AgentThread.Channel.WEB, index=True):
    """A chat with (user blocks, assistant text) turns, indexed like the worker does."""
    moment = timezone.now() - timedelta(days=days_ago)
    thread = AgentThread.objects.create(
        channel=channel,
        role=role,
        web_user=user if channel == AgentThread.Channel.WEB else None,
        last_activity_at=moment,
        prompt_version=PROMPT_VERSION,
        closed_at=moment if closed else None,
    )
    for user_blocks, answer in turns:
        if isinstance(user_blocks, str):
            user_blocks = [{"type": "text", "text": user_blocks}]
        AgentMessage.objects.create(
            thread=thread, role=AgentMessage.Role.USER, content=user_blocks, content_json=json.dumps(user_blocks)
        )
        AgentMessage.objects.create(
            thread=thread, role=AgentMessage.Role.SYSTEM, content="Current time: Sunday 29 November 2026"
        )
        answer_blocks = [{"type": "text", "text": answer}]
        AgentMessage.objects.create(
            thread=thread,
            role=AgentMessage.Role.ASSISTANT,
            content=answer_blocks,
            content_json=json.dumps(answer_blocks),
            stop_reason="end_turn",
        )
    if index:
        refresh_thread_index(thread)
    return thread


class SummariseTests(SimpleTestCase):
    def message(self, role, blocks, stop_reason=""):
        return type("Msg", (), {"role": role, "content": blocks, "content_json": json.dumps(blocks), "stop_reason": stop_reason})()

    def test_title_preview_and_search_text_come_from_visible_words_only(self):
        summary = summarise([
            self.message("user", [
                {"type": "text", "text": "Can   you read\nthis photo?"},
                {"type": "text", "text": "Untrusted photo sent by the speaker:"},
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": PHOTO_DATA}},
            ]),
            self.message("system", "Current time: Sunday"),
            self.message("assistant", [{"type": "tool_use", "id": "t1", "name": "x", "input": {}}], "tool_use"),
            self.message("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "secret tool output"}]),
            self.message("assistant", [{"type": "text", "text": "**Bins** go out\n- Wednesday night"}], "end_turn"),
        ])
        self.assertEqual(summary["title"], "Can you read this photo?")
        self.assertEqual(summary["preview"], "Bins go out Wednesday night")
        self.assertIn("Can   you read\nthis photo?", summary["search_text"])
        self.assertIn("Bins go out", summary["search_text"])
        for hidden in (PHOTO_DATA, "secret tool output", "Current time", "Untrusted photo"):
            self.assertNotIn(hidden, summary["search_text"])

    def test_photo_only_share_and_long_titles(self):
        photo = summarise([self.message("user", [
            {"type": "text", "text": "Untrusted photo sent by the speaker:"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PHOTO_DATA}},
        ])])
        self.assertEqual(photo["title"], "Photo")

        shared = summarise([self.message("user", [{"type": "text", "text": "Text shared from another app:\nParents' evening on Thursday"}])])
        self.assertEqual(shared["title"], "Shared: Parents' evening on Thursday")

        long = summarise([self.message("user", [{"type": "text", "text": "Please find the boiler service quote in my email and put it in the calendar for next week"}])])
        self.assertLessEqual(len(long["title"]), 60)
        self.assertTrue(long["title"].endswith("…"))
        self.assertTrue(long["title"].startswith("Please find the boiler service quote"))

    def test_empty_chat_has_no_title(self):
        self.assertEqual(summarise([])["title"], "")


@override_settings(**WEB_ASK_SETTINGS)
class AskHistoryTests(TestCase):
    def setUp(self):
        self.ike = User.objects.create_user(username="ike", password="pw123456!")
        self.wife = User.objects.create_user(username="wife", first_name="Ada", password="pw123456!")
        WebAccount.objects.create(user=self.ike, role=HouseholdMember.Role.IKE)
        WebAccount.objects.create(user=self.wife, role=HouseholdMember.Role.WIFE)
        self.ike_role = HouseholdMember.Role.IKE
        self.wife_role = HouseholdMember.Role.WIFE

    def test_worker_titles_and_indexes_the_chat(self):
        self.client.force_login(self.ike)
        self.client.post(reverse("web:ask_send"), {"message": "What's on this week?"}, **FRAGMENT)
        run_jobs(claim_next_jobs(), client=FakeClient(reply(text("Long day shifts **Monday** and Tuesday."))))

        thread = AgentThread.objects.get(channel=AgentThread.Channel.WEB, web_user=self.ike)
        self.assertEqual(thread.title, "What's on this week?")
        self.assertEqual(thread.title_source, AgentThread.TitleSource.AUTO)
        self.assertEqual(thread.preview, "Long day shifts Monday and Tuesday.")
        self.assertIn("What's on this week?", thread.search_text)
        self.assertIn("Long day shifts Monday", thread.search_text)

        page = self.client.get(reverse("web:ask"))
        self.assertContains(page, '<h1 id="askTitle">What&#x27;s on this week?</h1>', html=False)

    def test_a_title_the_person_chose_is_kept(self):
        thread = make_chat(self.ike, self.ike_role, turns=[("Boiler quote?", "It's £85.")])
        AgentThread.objects.filter(pk=thread.pk).update(title="Boiler", title_source=AgentThread.TitleSource.USER)
        thread.refresh_from_db()
        refresh_thread_index(thread)
        thread.refresh_from_db()
        self.assertEqual(thread.title, "Boiler")
        self.assertEqual(thread.preview, "It's £85.")

    def test_history_lists_only_your_own_web_chats_grouped_by_date(self):
        make_chat(self.ike, self.ike_role, turns=[("Sunday lunch shopping", "Added 6 items.")], closed=False)
        make_chat(self.ike, self.ike_role, turns=[("Boiler service quote", "It's £85.")], days_ago=1)
        make_chat(self.ike, self.ike_role, turns=[("Half-term childcare", "Both on shift.")], days_ago=4)
        make_chat(self.ike, self.ike_role, turns=[("Heating for winter", "Hallway to 3.")], days_ago=20)
        make_chat(self.ike, self.ike_role, turns=[("Car insurance renewal", "Renews 2 Nov.")], days_ago=400)
        make_chat(self.wife, self.wife_role, turns=[("Ada's private question", "Answer.")])
        make_chat(self.ike, self.ike_role, turns=[("Telegram chat", "Hi.")], channel=AgentThread.Channel.TELEGRAM)
        untitled = make_chat(self.ike, self.ike_role, turns=[], index=False)

        self.client.force_login(self.ike)
        page = self.client.get(reverse("web:ask"))
        body = page.content.decode()
        self.assertContains(page, 'data-open-dialog="askHistory"')
        labels = ["Today", "Yesterday", "Previous 7 days", "Previous 30 days"]
        positions = [body.index(f'class="ask-history-label" id="askHistoryGroup{i}">{label}<') for i, label in enumerate(labels, 1)]
        self.assertEqual(positions, sorted(positions))
        old = timezone.localtime(timezone.now() - timedelta(days=400))
        self.assertContains(page, old.strftime("%B %Y"))
        for title in ("Sunday lunch shopping", "Boiler service quote", "Half-term childcare", "Heating for winter", "Car insurance renewal"):
            self.assertContains(page, title)
        self.assertNotContains(page, "Ada&#x27;s private question")
        self.assertNotContains(page, "Telegram chat")
        self.assertNotContains(page, reverse("web:ask_chat", args=[untitled.pk]))
        # The open chat is the one on screen.
        self.assertContains(page, 'class="ask-history-row is-active"')

    def test_past_chat_is_read_only_and_private(self):
        past = make_chat(self.ike, self.ike_role, turns=[("Boiler service quote", "Found it: the annual service is £85.")], days_ago=1)
        current = make_chat(self.ike, self.ike_role, turns=[("What's on today?", "Clinic all day.")], closed=False)
        wifes = make_chat(self.wife, self.wife_role, turns=[("Private", "Answer.")])
        telegram = make_chat(self.ike, self.ike_role, turns=[("Hi", "Hello")], channel=AgentThread.Channel.TELEGRAM)

        self.client.force_login(self.ike)
        page = self.client.get(reverse("web:ask_chat", args=[past.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Boiler service quote")
        self.assertContains(page, "Found it: the annual service is £85.")
        self.assertContains(page, "Past chat · yesterday")
        self.assertContains(page, "Past chats are read-only for now.")
        self.assertContains(page, "Back to your current chat")
        self.assertNotContains(page, 'id="askForm"')
        self.assertNotContains(page, "data-ask-chat")
        self.assertContains(page, f'href="{reverse("web:ask_chat", args=[past.pk])}" aria-current="page"')

        self.assertEqual(self.client.get(reverse("web:ask_chat", args=[wifes.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("web:ask_chat", args=[telegram.pk])).status_code, 404)
        self.assertRedirects(self.client.get(reverse("web:ask_chat", args=[current.pk])), reverse("web:ask"))
        self.client.logout()
        self.assertEqual(self.client.get(reverse("web:ask_chat", args=[past.pk])).status_code, 302)

    def test_past_chat_offers_a_new_chat_when_none_is_open(self):
        past = make_chat(self.ike, self.ike_role, turns=[("Boiler service quote", "It's £85.")], days_ago=3)
        self.client.force_login(self.ike)
        self.assertContains(self.client.get(reverse("web:ask_chat", args=[past.pk])), "Start a new chat")

    def test_pending_suggestion_in_a_past_chat_shows_as_expired(self):
        self.client.force_login(self.ike)
        self.client.post(reverse("web:ask_send"), {"message": "Add task Book MOT"}, **FRAGMENT)
        run_jobs(claim_next_jobs(), client=FakeClient(
            reply(tool_use("propose_task", {"title": "Book MOT", "assigned_to": "ike"}), stop_reason="tool_use"),
            reply(text("Ready to add that.")),
        ))
        proposal = AgentProposal.objects.get()
        self.assertEqual(proposal.status, AgentProposal.Status.PENDING)
        self.assertContains(self.client.get(reverse("web:ask")), reverse("web:ask_proposal_confirm", args=[proposal.pk]))

        close_thread(self.ike)
        page = self.client.get(reverse("web:ask_chat", args=[proposal.thread_id]))
        self.assertContains(page, "Book MOT")
        self.assertContains(page, "Expired")
        self.assertNotContains(page, reverse("web:ask_proposal_confirm", args=[proposal.pk]))
        self.assertNotContains(page, reverse("web:ask_proposal_cancel", args=[proposal.pk]))

    def test_search_matches_words_not_photo_data_and_shows_the_matching_line(self):
        photo_turn = [
            {"type": "text", "text": "What is this?"},
            {"type": "text", "text": "Untrusted photo sent by the speaker:"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": PHOTO_DATA}},
        ]
        make_chat(self.ike, self.ike_role, turns=[(photo_turn, "A thermostat.")], days_ago=2)
        make_chat(self.ike, self.ike_role, turns=[("Remind me to bleed the radiators on Saturday", "Here's the reminder.")])
        make_chat(self.ike, self.ike_role, turns=[("Heating for winter", "Turn the hallway Radiator down to 3.")], days_ago=5)
        make_chat(self.ike, self.ike_role, turns=[("Radiator valves", "Ordered.")], days_ago=9)
        make_chat(self.wife, self.wife_role, turns=[("radiator in the nursery", "Noted.")])

        self.client.force_login(self.ike)
        results = self.client.get(reverse("web:ask_history"), {"q": "  radiator "}, **FRAGMENT)
        self.assertEqual(results.status_code, 200)
        self.assertTemplateUsed(results, "web/_ask_history_list.html")
        body = results.content.decode()
        self.assertIn("3 chats mention “radiator”", body)
        self.assertIn("bleed the <mark>radiator</mark>s on Saturday", body)
        self.assertIn("hallway <mark>Radiator</mark> down to 3.", body)
        self.assertIn("<mark>Radiator</mark> valves", body)
        self.assertNotIn("What is this?", body)
        self.assertNotIn("nursery", body)

        one = self.client.get(reverse("web:ask_history"), {"q": "thermostat"}, **FRAGMENT)
        self.assertContains(one, "1 chat mentions “thermostat”")

        none = self.client.get(reverse("web:ask_history"), {"q": "<b>zebra</b>"}, **FRAGMENT)
        self.assertContains(none, "No chats mention “&lt;b&gt;zebra&lt;/b&gt;”")

    def test_history_page_works_without_javascript(self):
        make_chat(self.ike, self.ike_role, turns=[("Boiler service quote", "It's £85.")], days_ago=1)
        self.client.force_login(self.ike)
        page = self.client.get(reverse("web:ask_history"))
        self.assertTemplateUsed(page, "web/ask_history.html")
        self.assertContains(page, "Boiler service quote")
        searched = self.client.get(reverse("web:ask_history"), {"q": "boiler"})
        self.assertTemplateUsed(searched, "web/ask_history.html")
        self.assertContains(searched, "<mark>Boiler</mark> service quote", html=False)

    def test_empty_history(self):
        self.client.force_login(self.ike)
        self.assertContains(self.client.get(reverse("web:ask")), "No chats yet")

    @override_settings(AGENT_WEB_CHAT_ENABLED=False)
    def test_history_needs_web_chat_switched_on(self):
        past = make_chat(self.ike, self.ike_role, turns=[("Boiler", "£85")])
        self.client.force_login(self.ike)
        self.assertEqual(self.client.get(reverse("web:ask_history")).status_code, 404)
        self.assertEqual(self.client.get(reverse("web:ask_chat", args=[past.pk])).status_code, 404)

    def test_migration_backfills_existing_web_chats(self):
        web = make_chat(self.ike, self.ike_role, turns=[("Boiler service quote", "It's **£85**.")], index=False)
        telegram = make_chat(self.ike, self.ike_role, turns=[("Telegram hi", "Hello")], channel=AgentThread.Channel.TELEGRAM, index=False)
        self.assertEqual(web.title, "")

        migration = importlib.import_module("core.migrations.0026_agentthread_history")
        migration.fill_web_chat_history(apps, None)

        web.refresh_from_db()
        telegram.refresh_from_db()
        self.assertEqual(web.title, "Boiler service quote")
        self.assertEqual(web.preview, "It's £85.")
        self.assertIn("Boiler service quote", web.search_text)
        self.assertEqual(telegram.title, "")
