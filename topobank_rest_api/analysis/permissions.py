from rest_framework.permissions import BasePermission

from topobank_rest_api.authorization.permissions import EDIT, ObjectPermission


class WorkflowPermissions(BasePermission):
    def has_object_permission(self, request, view, obj):
        # This only works for Workflow models
        return obj.has_permission(request.user)


class ResultPermission(ObjectPermission):
    """Reading a result needs view on it; renewing and deleting it need edit.

    Deleting needs no more than renewing, which replaces the result. The user
    who submits a result is granted edit on it, so that is also what lets them
    delete their own.
    """

    def has_object_permission(self, request, view, obj):
        if request.method == "DELETE":
            obj.authorize_user(request.user, EDIT)
            return True
        return super().has_object_permission(request, view, obj)
