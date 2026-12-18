topobank-rest-api
=================

This module contains the Django REST Framework (DRF) implementation for topobank.
It provides serializers, views, and URL configurations for the REST API.

Compatibility with TopoBank
---------------------------

The package does not declare its dependency on TopoBank, so upgrade the two
together and run TopoBank's migrations (``python manage.py migrate``) before
serving requests. Features that need a recent TopoBank:

- The order of the measurements of a dataset (the ``position`` of a
  measurement and the ``measurement-order`` route of a dataset) needs the first
  TopoBank release that includes ContactEngineering/topobank#1496, and its
  migration ``manager.0099_topography_position``. With an older TopoBank, every
  v2 measurement endpoint fails, because the measurement has no ``position``.
