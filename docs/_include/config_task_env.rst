A few common environment variables are defined for every task.

|

``TASK_ID``
    Universal identifier (UUID) for the current task.

``TASK_ARGS``
    Original input command-line argument line.
    Equivalent to ``{}``, see :ref:`templates <templates>` section.

``TASK_SUBMIT_ID``
    Universal identifier (UUID) for *submitting* application instance.

``TASK_SUBMIT_HOST``
    Hostname of *submitting* application instance.

``TASK_SUBMIT_TIME``
    Timestamp task was submitted.

``TASK_SERVER_ID``
    Universal identifier (UUID) for *server* application instance.

``TASK_SERVER_HOST``
    Hostname of *server* application instance.

``TASK_SCHEDULE_TIME``
    Timestamp task was scheduled by server.

``TASK_CLIENT_ID``
    Universal identifier (UUID) for *client* application instance.

``TASK_CLIENT_HOST``
    Hostname of *client* application instance.

``TASK_COMMAND``
    Final command line for task.

``TASK_ATTEMPT``
    Integer number of attempts for current task (starts at 1).

``TASK_PREVIOUS_ID``
    Universal identifier (UUID) for previous attempt (if any).

``TASK_CWD``
    Current working directory for the current task.

``TASK_START_TIME``
    Timestamp task began execution.

``TASK_WAITED``
    Time in seconds between task submit time and schedule time.

``TASK_OUTPATH``
    Absolute file path where standard output is directed (if defined).

``TASK_ERRPATH``
    Absolute file path where standard error is directed (if defined).

``TASK_CSVPATH``
    Absolute file path where resource metrics are written (if defined).

.. versionchanged:: 2.10.0
   :pr:`131`: while the client captures a file (``--capture`` for ``TASK_OUTPATH`` and ``TASK_ERRPATH``,
   ``--monitor`` for ``TASK_CSVPATH``), its path names the task's spool file under the site's
   ``lib/task/`` directory, sharded by the last four hex digits of the task id
   (``lib/task/<xx>/<yy>/<id>.out``), so that no directory holds more than 256 entries above the
   files. Otherwise it names ``lib/task/<id>.out`` (and ``.err``, ``.csv``), as before.

``TASK_SLOT``
    Zero-based execution slot of the task's executor (``0 .. N-1`` for a client
    running ``N`` tasks in parallel). Stable for the executor's lifetime; use it to
    pin resources (cores, GPUs) without colliding with sibling tasks. Defaults to ``0``.

``TASK_SLOT_COUNT``
    Number of concurrent executors on the client (``N``). Defaults to ``1``.

.. versionadded:: 2.9.0
   ``TASK_SLOT`` and ``TASK_SLOT_COUNT`` (:pr:`52`).

|

Any user-defined tags are included as environment variables as well with
``TASK_TAG_`` as a prefix. For example, some tag ``site:us-west-1`` would be
exposed as ``TASK_TAG_SITE=us-west-1``.

|

Further, any environment variable defined by the user with ``HYPERSHELL_EXPORT_`` will be
injected into the task environment sans prefix, its name and value as written; e.g.,
``HYPERSHELL_EXPORT_FOO`` would define ``FOO``, and ``HYPERSHELL_EXPORT_RunId=007`` would define
``RunId=007``, in the task environment. You can also define such variables in the ``export``
section of your configuration file(s), whose names are upper-cased (as below). For the same task
variable name, the environment's value wins over a file's; ``HYPERSHELL_EXPORT_foo`` beside a
file's ``foo`` gives a task both ``foo`` and ``FOO``.

.. versionchanged:: 2.9.0
   :pr:`113`: a ``HYPERSHELL_EXPORT_`` variable reaches tasks with its name and value as written.

For example,


.. admonition:: ~/.hypershell/config.toml
    :class: note

    .. code-block:: toml

        # File automatically created on 2022-07-02 11:57:29.332993
        # Settings here are merged automatically with defaults and environment variables

        [logging]
        level = "info"

        # Options defined as a list will be joined with a ":" on BSD/Linux or ";" on Windows
        # Environment variables will be in all-caps (e.g., FOO and PATH).
        [export]
        foo = "value"
        path = ["/some/bin", "/some/other/bin"]
