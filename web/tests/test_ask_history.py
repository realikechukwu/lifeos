"""Tests for Ask chat history: titles, previews and search text, the history
list, past chats and search. No live network calls."""

from datetime import timedelta
import importlib
import json
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from assistant.agent.history import refresh_thread_index, summarise
from assistant.agent.loop import PROMPT_VERSION
from assistant.agent.web import close_thread
from assistant.agent.worker import claim_next_jobs, run_jobs
from assistant.tests.test_agent import FakeClient, reply, server_error, text, tool_use
from core.models import (
    AgentJob,
    AgentMemory,
    AgentMessage,
    AgentProposal,
    AgentThread,
    AgentUpload,
    AuditLog,
    GeneratedDocument,
    HouseholdMember,
    Task,
    WebAccount,
)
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
    AgentMessage.objects.filter(thread=thread).update(created_at=moment)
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
        self.assertContains(page, '<span id="askTitle">What&#x27;s on this week?</span>', html=False)
        self.assertContains(page, 'data-open-dialog="askChatSheet"')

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

    def test_past_chat_page_and_privacy(self):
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
        self.assertContains(page, 'id="askForm"')
        self.assertContains(page, f'<input type="hidden" name="chat" id="askChatId" value="{past.pk}">', html=False)
        self.assertContains(page, "Carry on this chat…")
        self.assertNotContains(page, "data-ask-prompt")
        self.assertContains(page, f'href="{reverse("web:ask_chat", args=[past.pk])}" aria-current="page"')

        self.assertEqual(self.client.get(reverse("web:ask_chat", args=[wifes.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("web:ask_chat", args=[telegram.pk])).status_code, 404)
        self.assertRedirects(self.client.get(reverse("web:ask_chat", args=[current.pk])), reverse("web:ask"))
        self.client.logout()
        self.assertEqual(self.client.get(reverse("web:ask_chat", args=[past.pk])).status_code, 302)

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


@override_settings(**WEB_ASK_SETTINGS)
class CarryOnChatTests(TestCase):
    def setUp(self):
        self.ike = User.objects.create_user(username="ike", password="pw123456!")
        self.wife = User.objects.create_user(username="wife", first_name="Ada", password="pw123456!")
        WebAccount.objects.create(user=self.ike, role=HouseholdMember.Role.IKE)
        WebAccount.objects.create(user=self.wife, role=HouseholdMember.Role.WIFE)
        self.role = HouseholdMember.Role.IKE
        self.client.force_login(self.ike)

    def send(self, message, chat=None):
        data = {"message": message}
        if chat is not None:
            data["chat"] = chat
        return self.client.post(reverse("web:ask_send"), data, **FRAGMENT)

    def test_sending_from_a_past_chat_reopens_it(self):
        past = make_chat(self.ike, self.role, turns=[("Boiler service quote?", "It's £85, Tuesday at 8am.")], days_ago=1)
        current = make_chat(self.ike, self.role, turns=[("What's on today?", "Clinic all day.")], closed=False)

        response = self.send("Still need that slot, add it", chat=past.pk)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Still need that slot, add it")
        self.assertContains(response, 'aria-label="Today"')
        past.refresh_from_db()
        current.refresh_from_db()
        self.assertIsNone(past.closed_at)
        self.assertIsNotNone(current.closed_at)

        client = FakeClient(reply(text("Added to your calendar.")))
        run_jobs(claim_next_jobs(), client=client)
        self.assertIn("Boiler service quote?", json.dumps(client.calls[0]["messages"]))
        self.assertEqual(AgentMessage.objects.filter(thread=current).count(), 3)
        self.assertEqual(AgentThread.objects.get(web_user=self.ike, closed_at__isnull=True), past)
        self.assertFalse(AgentThread.objects.filter(continues=past).exists())

        page = self.client.get(reverse("web:ask"))
        self.assertContains(page, "It&#x27;s £85, Tuesday at 8am.")
        self.assertContains(page, "Added to your calendar.")
        self.assertContains(page, 'aria-label="Yesterday"')
        self.assertContains(page, 'aria-label="Today"')
        self.assertRedirects(self.client.get(reverse("web:ask_chat", args=[past.pk])), reverse("web:ask"))

    def test_a_chat_from_an_older_version_carries_on_in_a_linked_thread(self):
        past = make_chat(self.ike, self.role, turns=[("Car insurance renewal date?", "Your policy renews on 2 November.")], days_ago=30)
        AgentThread.objects.filter(pk=past.pk).update(prompt_version="older")

        self.send("Did I renew it?", chat=past.pk)
        new = AgentThread.objects.get(continues=past)
        self.assertIsNone(new.closed_at)
        self.assertEqual(new.prompt_version, PROMPT_VERSION)
        self.assertEqual(new.title, "Car insurance renewal date?")

        client = FakeClient(reply(text("I can't see a renewal email yet.")))
        run_jobs(claim_next_jobs(), client=client)
        sent = client.calls[0]["messages"]
        self.assertEqual([m["role"] for m in sent], ["user", "system"])
        context = sent[1]["content"]
        self.assertIn("reopened an earlier chat", context)
        self.assertIn("Ike: Car insurance renewal date?", context)
        self.assertIn("LifeOS: Your policy renews on 2 November.", context)

        # One chat in the list and in search, showing both parts.
        page = self.client.get(reverse("web:ask"))
        self.assertContains(page, "Your policy renews on 2 November.")
        self.assertContains(page, "I can&#x27;t see a renewal email yet.")
        self.assertContains(page, f'href="{reverse("web:ask_chat", args=[new.pk])}"')
        self.assertNotContains(page, f'href="{reverse("web:ask_chat", args=[past.pk])}"')
        results = self.client.get(reverse("web:ask_history"), {"q": "policy renews"}, **FRAGMENT)
        self.assertContains(results, "1 chat mentions")
        self.assertContains(results, reverse("web:ask_chat", args=[new.pk]))

        # The old link leads to the chat; carrying on again reopens the linked thread.
        self.assertRedirects(self.client.get(reverse("web:ask_chat", args=[past.pk])), reverse("web:ask"))
        close_thread(self.ike)
        self.assertRedirects(
            self.client.get(reverse("web:ask_chat", args=[past.pk])), reverse("web:ask_chat", args=[new.pk])
        )
        self.send("And the car tax?", chat=past.pk)
        self.assertEqual(AgentThread.objects.filter(web_user=self.ike).count(), 2)
        new.refresh_from_db()
        self.assertIsNone(new.closed_at)

    def test_cannot_carry_on_a_past_chat_while_lifeos_is_replying(self):
        past = make_chat(self.ike, self.role, turns=[("Boiler?", "£85.")], days_ago=1)
        self.send("What's on today?")
        response = self.send("Back to the boiler", chat=past.pk)
        self.assertContains(response, "still replying", status_code=409)
        past.refresh_from_db()
        self.assertIsNotNone(past.closed_at)
        self.assertEqual(AgentJob.objects.count(), 1)

    def test_a_rejected_message_leaves_the_past_chat_closed(self):
        past = make_chat(self.ike, self.role, turns=[("Boiler?", "£85.")], days_ago=1)
        response = self.send("   ", chat=past.pk)
        self.assertEqual(response.status_code, 400)
        past.refresh_from_db()
        self.assertIsNotNone(past.closed_at)
        self.assertFalse(AgentJob.objects.exists())

    def test_only_your_own_web_chats_can_be_carried_on(self):
        wifes = make_chat(self.wife, HouseholdMember.Role.WIFE, turns=[("Private", "Answer.")])
        telegram = make_chat(self.ike, self.role, turns=[("Hi", "Hello")], channel=AgentThread.Channel.TELEGRAM)
        for chat in (wifes.pk, telegram.pk, "abc"):
            self.assertEqual(self.send("hello", chat=chat).status_code, 404)
        self.assertFalse(AgentJob.objects.exists())
        wifes.refresh_from_db()
        self.assertIsNotNone(wifes.closed_at)


@override_settings(**WEB_ASK_SETTINGS)
class RenameAndDeleteChatTests(TestCase):
    def setUp(self):
        self.ike = User.objects.create_user(username="ike", password="pw123456!")
        self.wife = User.objects.create_user(username="wife", first_name="Ada", password="pw123456!")
        WebAccount.objects.create(user=self.ike, role=HouseholdMember.Role.IKE)
        WebAccount.objects.create(user=self.wife, role=HouseholdMember.Role.WIFE)
        self.role = HouseholdMember.Role.IKE
        self.client.force_login(self.ike)

    def test_rename(self):
        chat = make_chat(self.ike, self.role, turns=[("Can you find the boiler quote?", "£85.")], days_ago=1)
        url = reverse("web:ask_rename", args=[chat.pk])
        chat_url = reverse("web:ask_chat", args=[chat.pk])
        self.assertEqual(self.client.get(url).status_code, 405)

        self.assertRedirects(self.client.post(url, {"title": "  Boiler   service ", "next": chat_url}), chat_url)
        chat.refresh_from_db()
        self.assertEqual(chat.title, "Boiler service")
        self.assertEqual(chat.title_source, AgentThread.TitleSource.USER)
        refresh_thread_index(chat)
        chat.refresh_from_db()
        self.assertEqual(chat.title, "Boiler service")

        self.client.post(url, {"title": "   ", "next": chat_url})
        chat.refresh_from_db()
        self.assertEqual(chat.title, "Boiler service")

        self.assertRedirects(self.client.post(url, {"title": "Boiler", "next": "https://example.com/"}), chat_url)

        wifes = make_chat(self.wife, HouseholdMember.Role.WIFE, turns=[("Private", "Answer.")])
        self.assertEqual(self.client.post(reverse("web:ask_rename", args=[wifes.pk]), {"title": "Mine"}).status_code, 404)
        wifes.refresh_from_db()
        self.assertEqual(wifes.title, "Private")

    def test_delete_removes_the_chat_and_its_files_but_keeps_what_it_added(self):
        photo = SimpleUploadedFile("receipt.png", b"\x89PNG fake image", content_type="image/png")
        self.client.post(reverse("web:ask_send"), {"message": "Add task Book MOT", "attachment": photo}, **FRAGMENT)
        run_jobs(claim_next_jobs(), client=FakeClient(
            reply(tool_use("propose_task", {"title": "Book MOT", "assigned_to": "ike"}), stop_reason="tool_use"),
            reply(text("Ready to add that.")),
        ))
        proposal = AgentProposal.objects.get()
        self.client.post(reverse("web:ask_proposal_confirm", args=[proposal.pk]), **FRAGMENT)
        self.assertTrue(Task.objects.filter(title="Book MOT").exists())

        thread = proposal.thread
        job = AgentJob.objects.get(thread=thread)
        self.assertIn('"type": "image"', "".join(AgentMessage.objects.filter(thread=thread).values_list("content_json", flat=True)))
        AgentUpload.objects.create(job=job, role=self.role, filename="notes.txt", mime_type="text/plain", text="private notes")
        GeneratedDocument.objects.create(role=self.role, thread=thread, title="Letter", filename="letter.docx", content="Dear", data=b"docx")
        AgentMemory.objects.create(role=self.role, text="Prefers morning appointments")
        other = make_chat(self.ike, self.role, turns=[("Boiler?", "£85.")], days_ago=2)

        response = self.client.post(reverse("web:ask_delete", args=[thread.pk]), {"next": reverse("web:ask")})
        self.assertRedirects(response, reverse("web:ask"), fetch_redirect_response=False)
        self.assertFalse(AgentThread.objects.filter(pk=thread.pk).exists())
        self.assertFalse(AgentMessage.objects.filter(thread_id=thread.pk).exists())
        self.assertFalse(AgentProposal.objects.exists())
        self.assertFalse(AgentJob.objects.filter(pk=job.pk).exists())
        self.assertFalse(AgentUpload.objects.exists())
        self.assertFalse(GeneratedDocument.objects.exists())
        self.assertTrue(Task.objects.filter(title="Book MOT").exists())
        self.assertTrue(AgentMemory.objects.exists())
        self.assertTrue(AgentThread.objects.filter(pk=other.pk).exists())
        log = AuditLog.objects.get(action="agent_web_chat_deleted")
        self.assertEqual(log.details["threads"], 1)
        self.assertEqual(log.details["jobs"], 1)
        self.assertGreater(log.details["messages"], 0)
        self.assertNotIn("Book MOT", json.dumps(log.details))

        page = self.client.get(reverse("web:ask"))
        self.assertContains(page, "Chat deleted.")
        self.assertNotContains(page, "Add task Book MOT")

    def test_delete_removes_every_part_of_a_carried_on_chat_and_leaves_its_page(self):
        old = make_chat(self.ike, self.role, turns=[("Car insurance?", "Renews 2 Nov.")], days_ago=30)
        new = make_chat(self.ike, self.role, turns=[("Did I renew?", "Not yet.")], days_ago=1)
        AgentThread.objects.filter(pk=new.pk).update(continues=old)

        response = self.client.post(
            reverse("web:ask_delete", args=[old.pk]), {"next": reverse("web:ask_chat", args=[new.pk])}
        )
        self.assertRedirects(response, reverse("web:ask"))
        self.assertFalse(AgentThread.objects.filter(pk__in=[old.pk, new.pk]).exists())

    def test_delete_waits_for_a_reply_and_is_private(self):
        chat = make_chat(self.ike, self.role, turns=[("Boiler?", "£85.")], days_ago=1)
        self.client.post(reverse("web:ask_send"), {"message": "What's on today?"}, **FRAGMENT)
        self.client.post(reverse("web:ask_delete", args=[chat.pk]))
        self.assertTrue(AgentThread.objects.filter(pk=chat.pk).exists())
        self.assertContains(self.client.get(reverse("web:ask")), "Wait for LifeOS to finish replying")

        wifes = make_chat(self.wife, HouseholdMember.Role.WIFE, turns=[("Private", "Answer.")])
        self.assertEqual(self.client.post(reverse("web:ask_delete", args=[wifes.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("web:ask_delete", args=[chat.pk])).status_code, 405)
        self.assertTrue(AgentThread.objects.filter(pk=wifes.pk).exists())

    def test_history_rows_offer_rename_and_delete(self):
        chat = make_chat(self.ike, self.role, turns=[("Boiler service quote", "£85.")], days_ago=1)
        page = self.client.get(reverse("web:ask"))
        self.assertContains(page, f'data-rename-url="{reverse("web:ask_rename", args=[chat.pk])}"')
        self.assertContains(page, f'data-delete-url="{reverse("web:ask_delete", args=[chat.pk])}"')
        self.assertContains(page, 'id="askChatSheet"')


class TitleFakeClient(FakeClient):
    """A FakeClient that also answers the small title call (messages.create)."""

    def __init__(self, *responses, title=None):
        super().__init__(*responses)
        self.title_calls = []
        title_reply = title if title is not None else reply(text("Boiler service booking"))

        def create(**kwargs):
            self.title_calls.append(kwargs)
            if isinstance(title_reply, Exception):
                raise title_reply
            return title_reply

        self.messages = SimpleNamespace(create=create)


@override_settings(**{**WEB_ASK_SETTINGS, "AGENT_CHAT_TITLES_ENABLED": True, "AGENT_TITLE_MODEL": "claude-haiku-5-5"})
class ChatTitleTests(TestCase):
    def setUp(self):
        self.ike = User.objects.create_user(username="ike", password="pw123456!")
        WebAccount.objects.create(user=self.ike, role=HouseholdMember.Role.IKE)
        self.client.force_login(self.ike)

    def turn(self, message, client):
        self.client.post(reverse("web:ask_send"), {"message": message}, **FRAGMENT)
        run_jobs(claim_next_jobs(), client=client)
        return AgentThread.objects.get(web_user=self.ike, closed_at__isnull=True)

    def test_claude_names_the_chat_after_its_first_reply(self):
        client = TitleFakeClient(reply(text("They can come Tuesday at 8am for £85.")))
        thread = self.turn("Can you find the boiler service quote in my email?", client)

        self.assertEqual(thread.title, "Boiler service booking")
        self.assertEqual(thread.title_source, AgentThread.TitleSource.CLAUDE)
        self.assertEqual(AgentJob.objects.get().status, AgentJob.Status.DONE)
        call = client.title_calls[0]
        self.assertEqual(call["model"], "claude-haiku-5-5")
        self.assertEqual(call["output_config"], {"effort": "low"})
        self.assertNotIn("temperature", call)
        sent = call["messages"][0]["content"]
        self.assertIn("Person: Can you find the boiler service quote in my email?", sent)
        self.assertIn("LifeOS: They can come Tuesday at 8am for £85.", sent)

        updates = self.client.get(reverse("web:ask_updates"), {"after": 0}).json()
        self.assertEqual(updates["title"], "Boiler service booking")

        # Later turns don't ask again.
        self.turn("Book it", TitleFakeClient(reply(text("Done."))))
        self.assertEqual(len(client.title_calls), 1)
        thread.refresh_from_db()
        self.assertEqual(thread.title, "Boiler service booking")

    def test_later_turns_skip_the_title_call(self):
        self.turn("Can you find the boiler service quote?", TitleFakeClient(reply(text("£85."))))
        second = TitleFakeClient(reply(text("Done.")))
        self.turn("Book it", second)
        self.assertEqual(second.title_calls, [])

    def test_a_name_the_person_chose_is_never_replaced(self):
        self.turn("Boiler quote?", TitleFakeClient(reply(text("£85.")), title=reply(text("..."))))
        thread = AgentThread.objects.get(web_user=self.ike)
        AgentThread.objects.filter(pk=thread.pk).update(title="Boiler", title_source=AgentThread.TitleSource.USER)
        client = TitleFakeClient(reply(text("Booked.")))
        self.turn("Book it", client)
        thread.refresh_from_db()
        self.assertEqual(thread.title, "Boiler")
        self.assertEqual(client.title_calls, [])

    def test_a_failed_or_unusable_title_leaves_the_first_message_title(self):
        for title in (server_error(), reply(text("x"), stop_reason="refusal"), reply(text(""))):
            AgentThread.objects.all().delete()
            AgentJob.objects.all().delete()
            thread = self.turn("Can you find the boiler quote?", TitleFakeClient(reply(text("£85.")), title=title))
            self.assertEqual(thread.title, "Can you find the boiler quote?")
            self.assertEqual(thread.title_source, AgentThread.TitleSource.AUTO)
            self.assertEqual(AgentJob.objects.get().status, AgentJob.Status.DONE)

    @override_settings(AGENT_CHAT_TITLES_ENABLED=False)
    def test_titles_can_be_switched_off(self):
        client = TitleFakeClient(reply(text("£85.")))
        thread = self.turn("Boiler quote?", client)
        self.assertEqual(client.title_calls, [])
        self.assertEqual(thread.title_source, AgentThread.TitleSource.AUTO)


@override_settings(**WEB_ASK_SETTINGS)
class PinChatTests(TestCase):
    def setUp(self):
        self.ike = User.objects.create_user(username="ike", password="pw123456!")
        self.wife = User.objects.create_user(username="wife", first_name="Ada", password="pw123456!")
        WebAccount.objects.create(user=self.ike, role=HouseholdMember.Role.IKE)
        WebAccount.objects.create(user=self.wife, role=HouseholdMember.Role.WIFE)
        self.role = HouseholdMember.Role.IKE
        self.client.force_login(self.ike)

    def test_pinned_chats_sit_at_the_top_until_unpinned(self):
        make_chat(self.ike, self.role, turns=[("What's on today?", "Clinic.")])
        old = make_chat(self.ike, self.role, turns=[("Car insurance renewal", "2 Nov.")], days_ago=40)
        url = reverse("web:ask_pin", args=[old.pk])
        self.assertEqual(self.client.get(url).status_code, 405)

        self.assertRedirects(self.client.post(url, {"next": reverse("web:ask")}), reverse("web:ask"), fetch_redirect_response=False)
        old.refresh_from_db()
        self.assertIsNotNone(old.pinned_at)
        page = self.client.get(reverse("web:ask")).content.decode()
        self.assertIn("Chat pinned.", page)
        pinned_label = page.index('id="askHistoryGroup1">Pinned<')
        self.assertLess(pinned_label, page.index(">Car insurance renewal<"))
        self.assertLess(page.index(">Car insurance renewal<"), page.index('id="askHistoryGroup2">Today<'))
        self.assertEqual(page.count(f'href="{reverse("web:ask_chat", args=[old.pk])}"'), 1)
        self.assertIn('data-pinned="true"', page)

        self.assertContains(self.client.get(reverse("web:ask_chat", args=[old.pk])), "Unpin chat")
        self.client.post(url)
        old.refresh_from_db()
        self.assertIsNone(old.pinned_at)
        self.assertNotContains(self.client.get(reverse("web:ask")), ">Pinned<")

    def test_pins_are_private_and_survive_carrying_on(self):
        wifes = make_chat(self.wife, HouseholdMember.Role.WIFE, turns=[("Private", "Answer.")])
        self.assertEqual(self.client.post(reverse("web:ask_pin", args=[wifes.pk])).status_code, 404)

        past = make_chat(self.ike, self.role, turns=[("Car insurance?", "2 Nov.")], days_ago=30)
        AgentThread.objects.filter(pk=past.pk).update(prompt_version="older", pinned_at=timezone.now())
        self.client.post(reverse("web:ask_send"), {"message": "Did I renew?", "chat": past.pk}, **FRAGMENT)
        self.assertIsNotNone(AgentThread.objects.get(continues=past).pinned_at)
