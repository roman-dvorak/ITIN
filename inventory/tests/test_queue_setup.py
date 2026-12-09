from django.conf import settings
from django.test import SimpleTestCase


class QueueBrokerTests(SimpleTestCase):
    def test_configured_broker_can_be_created(self):
        """Triggering a task and the qcluster worker both need the broker's client library.

        django-q2 does not depend on the ``redis`` package, so it has to be listed in
        requirements.txt; without it every ``async_task`` call fails (HTTP 500 on /tasks/run/).
        Creating the broker opens no connection, so no Redis server is needed here.
        """
        from django_q.brokers import get_broker

        broker = get_broker()
        expected = "ORM" if settings.Q_CLUSTER.get("orm") else "Redis"
        self.assertIn(expected.lower(), type(broker).__module__.lower())
