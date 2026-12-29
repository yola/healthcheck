import threading

from healthcheck.utils import file_exists


class HealthCheck(object):
    """Base class for all checks."""
    check_id = None

    def __init__(self, is_critical=True, check_id=None):
        """Possible arguments:

            - check_id: ID of check. It overrides class-level check_id. If it's
                not defined neither at class level nor here, the error is
                raised.
            - is_critical: True/False. If True and check is failed, overall
                system health considered as "NOT ok". Otherwise,
        """
        self.is_critical = is_critical
        if check_id:
            self.check_id = check_id

        if self.check_id is None:
            raise ValueError('You must specify check_id for the check %s.' %
                             (self.__class__.__name__,))

        self._ok = None
        self._details = {}
        # Guards _ok and _details, so that a check shared between threads
        # never exposes the state of a run which is still in progress.
        self._lock = threading.RLock()

    def run(self):
        """If you create your own HealthCheck, it should implement .run()
        method, which sets self._ok and self._details properties."""
        raise ValueError(
            'You must override "run" method for check %s.' %
            (self.__class__.__name__,)
        )

    def _set_result(self, ok, details):
        """Publish the outcome of a run in a single step.

        A run should collect its result locally and publish it once through
        this method: readers then see either the previous result or the new
        one, never a run which is half done.
        """
        with self._lock:
            self._ok = ok
            self._details = details

    def _get_result(self):
        """Return the (is_ok, details) pair of the last finished run."""
        with self._lock:
            if self._ok is None:
                raise RuntimeError(
                    'You must call .run() first. And your run() must '
                    'set self._ok and self._details properties')
            return self._ok, self._details

    @property
    def is_ok(self):
        return self._get_result()[0]

    @property
    def details(self):
        return self._get_result()[1]

    def as_dict(self):
        ok, details = self._get_result()
        return {'status': 'ok' if ok else 'FAILED',
                'details': details}


class ListHealthCheck(HealthCheck):
    """Base class for checks, which verify list of items in one check.

    Usage:
    ------
        See examples are below - DjangoDBsHealthCheck and FilesExistHealthCheck
    """

    def __init__(self, items=None, **kwargs):
        super(ListHealthCheck, self).__init__(**kwargs)

        if not items and not self.items:
            raise ValueError('You have to specify items inside class or '
                             'pass items list on object construction')
        self.kwarg_items = items


    def run(self):
        ok = True
        details = {}

        for item in self.kwarg_items or self.items:
            item_ok, item_details = self.check_item(item)
            if not item_ok:
                ok = False

            details.update(item_details)

        # Publish the whole result at once: a reader on another thread must
        # not see "ok" with no details while the items are still checked.
        self._set_result(ok, details)

    def check_item(self, item):
        """ This is called to check each item. It must return the following:
        <item_check_status>, {<item_id>: <item_check_details}

        Examples:
            False, {'my_first_db': 'No Connection!'};
            True, {'file /etc/passwd': 'file exists'}
        """


class DjangoDBsHealthCheck(ListHealthCheck):
    """Fails if at least one of configured Django DBs is not usable."""

    check_id = 'Django Databases Health Check'

    @property
    def items(self):
        from django.db import connections
        return connections.all()

    def check_item(self, connection):
        from django.db.utils import OperationalError
        try:
            connection.ensure_connection()
        except OperationalError:
            db_ok = False
        else:
            db_ok = connection.is_usable()
        details = {connection.alias: 'ok' if db_ok else 'FAILED'}
        return db_ok, details


class FilesExistHealthCheck(ListHealthCheck):
    """Fails if at least one of passed files doesn't exist."""

    def check_item(self, filename):
        try:
            ok = file_exists(filename)
        except OSError as e:
            ok = False
            description = 'ERROR: ' + str(e.strerror)
        else:
            description = 'exists' if ok else 'NO SUCH FILE'
        details = {filename: description}
        return ok, details


class FilesDontExistHealthCheck(ListHealthCheck):
    """Fails if at least one of passed files exists."""

    def check_item(self, filename):
        try:
            ok = not file_exists(filename)
        except OSError as e:
            ok = False
            description = 'ERROR: ' + str(e.strerror)
        else:
            description = 'no such file' if ok else 'FILE EXISTS'
        details = {filename: description}
        return ok, details


class HealthChecker(object):
    """Health Checker class.

    Usage:

        system_health_checker = HealthChecker([
             DjangoDBHealthCheck(),
             FilesExistHealthCheck(('/etc/passwd', '/var/run/apache.run'),
             FilesDontExistHealthCheck(('/var/tmp/EMERGENCY',))
        ])

        system_health_ok, details = system_health_checker()
    """

    def __init__(self, checks):
        self._checks = self._validate_checks(checks)

    def _validate_checks(self, checks):
        for check in checks:
            if not isinstance(check, HealthCheck):
                raise ValueError(
                    'HealthChecker requires a list of '
                    'HealthCheck subclasses, {0} passed'.format(check))

        if len(set([c.check_id for c in checks])) < len(checks):
            raise ValueError('Duplicate check IDs detected.')

        return checks

    def __call__(self):
        overall_details = {}
        for check in self._checks:
            check.run()
            overall_details.update({check.check_id: check.as_dict()})

        overall_status = self._assess_overall_status()
        return overall_status, overall_details

    def _assess_overall_status(self):
        if not self._checks:
            return True
        failed_checks = [check for check in self._checks if not check.is_ok]
        failed_critical_checks = [
            check for check in failed_checks if check.is_critical]

        # If any of critical checks failed, or all checks failed, system
        # state is False (means "bad").
        if failed_critical_checks or len(failed_checks) == len(self._checks):
            return False

        return True
