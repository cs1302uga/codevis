"""Verify that the contributor checks run on the public fork revision."""

import json
import os
import pathlib
import unittest


class PublicForkTest(unittest.TestCase):
    """Check the pull request event for the temporary public fork."""

    def test_public_fork_event(self) -> None:
        """Confirm the runner received the fork and the reviewed base."""
        path = pathlib.Path(os.environ["GITHUB_EVENT_PATH"])
        event = json.loads(path.read_text(encoding="utf-8"))
        request = event["pull_request"]
        origin = request["head"]["repo"]
        target = request["base"]["repo"]
        self.assertEqual(os.environ["GITHUB_EVENT_NAME"], "pull_request")
        self.assertEqual(origin["id"], 1496065571)
        self.assertEqual(target["id"], 1484487419)
        self.assertTrue(origin["fork"])
        self.assertFalse(origin["private"])
        self.assertFalse(target["private"])
        self.assertEqual(request["head"]["ref"], "chore/2-public-fork-check")
        self.assertEqual(request["base"]["ref"], "main")
        self.assertEqual(
            request["base"]["sha"],
            "33077999ef42358bc05994378babeb03bfe76d34c392882eb4a38bde450817d5",
        )
