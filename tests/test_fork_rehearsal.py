"""Confirm this temporary check runs on a private cross-repository PR."""

import json
import os
import pathlib
import unittest


class ForkRehearsal(unittest.TestCase):
    """Check the repository pair in the pull request event."""

    def test_private_fork_event(self) -> None:
        """Verify the runner received this fork and the reviewed base."""
        path = pathlib.Path(os.environ["GITHUB_EVENT_PATH"])
        event = json.loads(path.read_text(encoding="utf-8"))
        request = event["pull_request"]
        origin = request["head"]["repo"]
        target = request["base"]["repo"]
        self.assertEqual(os.environ["GITHUB_EVENT_NAME"], "pull_request")
        self.assertEqual(origin["id"], 1496038616)
        self.assertEqual(target["id"], 1484487419)
        self.assertTrue(origin["fork"])
        self.assertTrue(origin["private"])
        self.assertTrue(target["private"])
        self.assertEqual(request["base"]["ref"], "main")
        self.assertEqual(
            request["base"]["sha"],
            "33077999ef42358bc05994378babeb03bfe76d34c392882eb4a38bde450817d5",
        )
