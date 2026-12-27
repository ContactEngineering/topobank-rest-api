"""
Object-level permission checks on the v1 result endpoint
(``/analysis/api/result/<pk>/``).
"""

import pytest
from django.urls import reverse
from topobank.analysis.models import WorkflowResult
from topobank.testing.factories import (
    SurfaceFactory,
    Topography1DFactory,
    TopographyAnalysisFactory,
    UserFactory,
)


@pytest.fixture
def alice_result(test_workflow):
    alice = UserFactory(username="alice")
    surface = SurfaceFactory(created_by=alice)
    topo = Topography1DFactory(surface=surface)
    result = TopographyAnalysisFactory(
        user=alice,
        subject_topography=topo,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.SUCCESS,
    )
    return alice, surface, result


def _url(result):
    return reverse("analysis:result-detail", kwargs=dict(pk=result.id))


@pytest.mark.django_db
def test_owner_can_retrieve(api_client, alice_result):
    alice, _, result = alice_result
    api_client.force_login(alice)
    assert api_client.get(_url(result)).status_code == 200


@pytest.mark.django_db
def test_other_user_cannot_retrieve(api_client, alice_result):
    _, _, result = alice_result
    api_client.force_login(UserFactory(username="bob"))
    assert api_client.get(_url(result)).status_code in (403, 404)


@pytest.mark.django_db
def test_anonymous_cannot_retrieve(api_client, alice_result):
    _, _, result = alice_result
    assert api_client.get(_url(result)).status_code in (401, 403, 404)


@pytest.mark.django_db
def test_other_user_cannot_delete(api_client, alice_result):
    _, _, result = alice_result
    api_client.force_login(UserFactory(username="bob"))
    response = api_client.delete(_url(result))
    assert response.status_code in (403, 404)
    assert WorkflowResult.objects.filter(id=result.id).exists()


@pytest.mark.django_db
def test_view_only_user_cannot_renew(api_client, alice_result):
    _, _, result = alice_result
    bob = UserFactory(username="bob")
    result.permissions.grant_for_user(bob, "view")
    api_client.force_login(bob)
    response = api_client.put(_url(result))
    assert response.status_code in (403, 404)


@pytest.mark.django_db
def test_edit_user_can_renew(api_client, alice_result):
    # `Workflow.submit` grants the submitting user "edit" on the result
    alice, _, result = alice_result
    result.permissions.grant_for_user(alice, "edit")
    api_client.force_login(alice)
    assert api_client.put(_url(result)).status_code == 201


@pytest.mark.django_db
def test_full_user_can_delete(api_client, alice_result):
    alice, _, result = alice_result
    result.permissions.grant_for_user(alice, "full")
    api_client.force_login(alice)
    assert api_client.delete(_url(result)).status_code == 204
    assert not WorkflowResult.objects.filter(id=result.id).exists()


#
# Each permission level, and each method, on a single result
#


@pytest.fixture
def bob():
    return UserFactory(username="bob")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "allow, may_read, may_renew, may_delete",
    [
        (None, False, False, False),
        ("view", True, False, False),
        # Deleting needs no more than renewing, which replaces the result
        ("edit", True, True, True),
        ("full", True, True, True),
    ],
)
def test_each_level_allows_what_it_names(
    api_client, alice_result, bob, allow, may_read, may_renew, may_delete
):
    _, _, result = alice_result
    if allow is not None:
        result.permissions.grant_for_user(bob, allow)
    api_client.force_login(bob)

    response = api_client.get(_url(result))
    assert (response.status_code == 200) is may_read
    if not may_read:
        assert response.status_code in (403, 404)
        # Nothing of the result is in the refusal
        assert "kwargs" not in (response.data or {})

    response = api_client.put(_url(result))
    assert (response.status_code == 201) is may_renew
    if not may_renew:
        assert response.status_code in (403, 404)

    response = api_client.delete(_url(result))
    assert (response.status_code == 204) is may_delete
    if not may_delete:
        assert response.status_code in (403, 404)
    assert WorkflowResult.objects.filter(id=result.id).exists() is not may_delete


@pytest.mark.django_db
def test_a_refused_renewal_submits_nothing(api_client, alice_result, bob):
    _, _, result = alice_result
    result.permissions.grant_for_user(bob, "view")
    before = WorkflowResult.objects.count()
    api_client.force_login(bob)

    api_client.put(_url(result))

    assert WorkflowResult.objects.count() == before


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["put", "delete"])
def test_anonymous_cannot_change_a_result(api_client, alice_result, method):
    _, _, result = alice_result

    response = getattr(api_client, method)(_url(result))

    assert response.status_code in (401, 403, 404)
    assert WorkflowResult.objects.filter(id=result.id).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["put", "delete"])
def test_anonymous_cannot_change_a_result_everybody_may_read(
    api_client, alice_result, method
):
    """Reading without signing in is as far as a public result goes."""
    from topobank.authorization import get_anonymous_user

    _, _, result = alice_result
    result.permissions.grant_for_user(get_anonymous_user(), "view")
    assert api_client.get(_url(result)).status_code == 200

    response = getattr(api_client, method)(_url(result))

    assert response.status_code in (401, 403, 404)
    assert WorkflowResult.objects.filter(id=result.id).exists()


@pytest.mark.django_db
def test_a_result_everybody_may_read_is_read_only_for_other_users(
    api_client, alice_result, bob
):
    from topobank.authorization import get_anonymous_user

    _, _, result = alice_result
    result.permissions.grant_for_user(get_anonymous_user(), "view")
    api_client.force_login(bob)

    assert api_client.get(_url(result)).status_code == 200
    assert api_client.put(_url(result)).status_code in (403, 404)
    assert api_client.delete(_url(result)).status_code in (403, 404)
    assert WorkflowResult.objects.filter(id=result.id).exists()


@pytest.mark.django_db
def test_access_to_the_dataset_is_not_access_to_the_result(
    api_client, alice_result, bob
):
    """A result has permissions of its own: its submitter's."""
    _, surface, result = alice_result
    surface.permissions.grant_for_user(bob, "full")
    api_client.force_login(bob)

    assert api_client.get(_url(result)).status_code in (403, 404)
    assert api_client.delete(_url(result)).status_code in (403, 404)
    assert WorkflowResult.objects.filter(id=result.id).exists()


@pytest.mark.django_db
def test_a_result_that_does_not_exist_is_not_found(api_client, bob):
    api_client.force_login(bob)
    url = reverse("analysis:result-detail", kwargs=dict(pk=987654321))

    assert api_client.get(url).status_code == 404
    assert api_client.delete(url).status_code == 404


@pytest.mark.django_db
def test_other_user_cannot_read_the_dependencies(api_client, alice_result, bob):
    _, _, result = alice_result
    url = reverse("analysis:dependencies", kwargs=dict(workflow_id=result.id))
    api_client.force_login(bob)

    assert api_client.get(url).status_code in (403, 404)

    result.permissions.grant_for_user(bob, "view")
    assert api_client.get(url).status_code == 200


@pytest.mark.django_db
def test_the_submitter_can_delete_their_result(api_client, alice_result):
    """With what submitting a result grants on it, which is edit."""
    alice, _, result = alice_result
    assert result.permissions.get_for_user(alice) in ("edit", "full")
    result.permissions.revoke_from_user(alice)
    result.permissions.grant_for_user(alice, "edit")
    api_client.force_login(alice)

    assert api_client.delete(_url(result)).status_code == 204
    assert not WorkflowResult.objects.filter(id=result.id).exists()
