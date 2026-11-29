'''
Tests that the chatbot can only ever read from Grassroots, never write to it.

Run with: python manage.py test fieldtrial
'''

import json
import re
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, override_settings

from . import chat_backend
from .chat_backend import ReadOnlyViolation, check_read_only
from .chat_tools import TOOLS, run_tool

CHAT_MODULES = ["chat_data.py", "chat_tools.py", "chatbot.py", "views.py"]


def _service(name="Search Field Trials", level="simple", params=None):
    return {"services": [{"so:name": name, "start_service": True,
                          "parameter_set": {"level": level, "parameters": params or [
                              {"param": "FT Keyword Search", "current_value": "wheat"}]}}]}


class ReadOnlyRequestTests(SimpleTestCase):

    def test_chatbot_requests_are_allowed(self):
        sent = []
        with mock.patch.object(chat_backend.requests, "post") as post:
            post.return_value.json.return_value = {"results": []}
            post.side_effect = lambda url, data, **kw: sent.append(json.loads(data)) or post.return_value
            chat_backend.all_studies_metadata()
            chat_backend.search_studies("wheat")
            chat_backend.get_study("603e290902700f3758557214")
            chat_backend.search_studies_wizard("Paragon", [{"name": "HI_CalcFh_%", "min": 40}])
            chat_backend.search_measured_variables("")
        self.assertEqual(len(sent), 5)
        for kwargs in post.call_args_list:
            self.assertFalse(kwargs.kwargs["allow_redirects"])
            self.assertNotIn("auth", kwargs.kwargs)
            self.assertNotIn("cookies", kwargs.kwargs)

    def test_write_requests_are_blocked(self):
        blocked = [
            _service(name="Submit Field Trials"),
            _service(name="Edit Field Trial Rack"),
            _service(name="Delete Field Trials"),
            _service(name="Manage Field Trials"),
            _service(params=[{"param": "ST Delete", "current_value": True}]),
            _service(params=[{"param": "FT Keyword Search", "current_value": {"$where": "1"}}]),
            _service(params=[{"param": "The level of data to get for matching Studies", "current_value": "Everything"}]),
            _service(params=[{"param": "ST Search Study Phenotypes", "current_value": [{"name": "x", "$set": 1}]}]),
            _service(level="admin"),
            dict(_service(), operations={"operation": "get_all_services"}),
            dict(_service(), user={"so:email": "someone@example.org"}),
            {"services": _service()["services"] * 2},
            {"services": [dict(_service()["services"][0], start_service=False)]},
            {"services": [dict(_service()["services"][0], config={"provider": "x"})]},
        ]
        for request in blocked:
            with self.subTest(request=request), self.assertRaises(ReadOnlyViolation):
                check_read_only(request)

    def test_blocked_request_is_never_sent(self):
        with mock.patch.object(chat_backend.requests, "post") as post:
            with self.assertRaises(ReadOnlyViolation):
                chat_backend._send(_service(name="Submit Field Trials"))
            post.assert_not_called()

    @override_settings(SERVER_URL="http://localhost:2000/grassroots/private_backend",
                       PRIVATE_SERVER_URL="http://localhost:2000/grassroots/private_backend")
    def test_private_backend_is_refused(self):
        with self.assertRaises(ReadOnlyViolation):
            chat_backend.backend_url()

    @override_settings(CHATBOT={"GRASSROOTS_URL": "http://10.0.152.54/grassroots/queen_bee_backend"})
    def test_queen_backend_is_refused(self):
        with self.assertRaises(ReadOnlyViolation):
            chat_backend.backend_url()

    def test_every_tool_only_sends_read_only_requests(self):
        '''Run each tool with typical arguments: whatever it sends must pass the check.'''
        sent = []

        def fake_send(request):
            check_read_only(request)
            sent.append(request)
            return json.dumps({"results": [{"status": 5, "results": []}]})

        args = {
            "search_studies": {"keywords": "wheat", "location": "Rothamsted"},
            "find_studies": {"accessions": ["Paragon"], "phenotypes": [{"name": "HI_CalcFh_%", "min": 1}]},
            "list_measured_variables": {"contains": "yield"},
            "get_study_overview": {"study": "603e290902700f3758557214"},
            "get_phenotype_summary": {"study": "603e290902700f3758557214", "phenotype": "yield"},
            "get_plot_data": {"study": "603e290902700f3758557214"},
        }
        self.assertEqual(set(args), {t["name"] for t in TOOLS}, "add new tools to this test")
        with mock.patch.object(chat_backend, "_send", side_effect=fake_send):
            for name, tool_args in args.items():
                run_tool(name, tool_args)   # errors (e.g. no data) are fine; sending a write is not
        self.assertTrue(sent)


class SingleRouteTests(SimpleTestCase):
    '''The chat modules must not reach Grassroots except through chat_backend.'''

    def test_chat_modules_do_not_bypass_chat_backend(self):
        here = Path(__file__).parent
        forbidden = re.compile(r"grassroots_fieldtrial_requests|grassroots_requests|SERVER_URL|requests\.(post|get|put|delete|patch)\(")
        for module in ["chat_data.py", "chat_tools.py", "chatbot.py"]:
            source = (here / module).read_text()
            self.assertIsNone(forbidden.search(source), f"{module} must use chat_backend for Grassroots requests")

    def test_chat_view_has_no_grassroots_access(self):
        source = (Path(__file__).parent / "views.py").read_text()
        body = source[source.index("def chat("):]
        body = body[:body.find("\ndef ", 1)] if "\ndef " in body[1:] else body
        self.assertNotRegex(body, r"get_study|get_plot|get_fieldtrial|search_fieldtrial|requests\.")
