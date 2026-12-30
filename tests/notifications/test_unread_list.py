"""Tests of the endpoint of the notification panel"""

import pytest
from django.urls import reverse
from topobank.notifications import notify
from topobank.testing.factories import UserFactory


@pytest.fixture
def url():
    return reverse("notifications:live_unread_notification_list")


@pytest.mark.django_db
def test_lists_own_notifications(client, url):
    user, other = UserFactory(), UserFactory()
    (own,) = notify(user, "dataset", "For the user", actor=other)
    notify(other, "dataset", "For somebody else", actor=user)
    client.force_login(user)

    data = client.get(url).json()

    assert data["unread_count"] == 1
    (entry,) = data["unread_list"]
    assert entry.pop("timestamp")
    assert entry == {
        "id": own.pk,
        "level": "info",
        "unread": True,
        "description": "For the user",
    }


@pytest.mark.django_db
def test_marks_the_listed_as_read(client, url):
    user, other = UserFactory(), UserFactory()
    for i in range(12):
        notify(user, "dataset", f"Number {i}")
    notify(other, "dataset", "For somebody else")
    client.force_login(user)

    data = client.get(url, {"mark_as_read": "true"}).json()

    # The newest come first, and only the listed ones are marked as read
    assert [n["description"] for n in data["unread_list"]] == [
        f"Number {i}" for i in range(11, 1, -1)
    ]
    assert data["unread_count"] == 2
    assert client.get(url).json()["unread_count"] == 2
    client.force_login(other)
    assert client.get(url).json()["unread_count"] == 1


@pytest.mark.django_db
def test_visitor_has_no_notifications(client, url):
    assert client.get(url).json() == {"unread_count": 0, "unread_list": []}
