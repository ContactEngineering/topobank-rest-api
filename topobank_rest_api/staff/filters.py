from django.db.models import F
from rest_framework import filters


class NullsLastOrderingFilter(filters.OrderingFilter):
    """
    Ordering filter that always sorts NULLs last.

    PostgreSQL defaults to NULLS FIRST on descending sorts, which would put
    every user who has never logged in at the top of a ``-last_login`` sort —
    the opposite of what the column is being sorted for.
    """

    def filter_queryset(self, request, queryset, view):
        ordering = self.get_ordering(request, queryset, view)
        if not ordering:
            return queryset

        terms = []
        for field in ordering:
            if field.startswith("-"):
                terms.append(F(field[1:]).desc(nulls_last=True))
            else:
                terms.append(F(field).asc(nulls_last=True))
        return queryset.order_by(*terms)
