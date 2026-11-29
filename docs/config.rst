.. _config:

Configuration
=============

|

.. include:: _include/config_intro.rst

------

Filesystem Paths
----------------

|

The `site` refers to the locations on the file system from which configuration files are found
and output files are written to. This entails a `library` (or `lib`) path for where to capture
outputs; a `log` path for where to write logs and exceptions; and a `config` file path. There
are two environment variables that play a role in modifying this behavior.

.. include:: _include/config_site_vars.rst

The paths to these locations is platform specific. On `Windows` and `macOS`, the program abides
by the conventions of that platform, just as on `Linux` (otherwise assumed `POSIX`). Below we
have enumerated all variations with `Library`, `Logs`, and `Config` in each case.

|

**Windows**
    **System**
        - ``%PROGRAMDATA%\HyperShell\Library``
        - ``%PROGRAMDATA%\HyperShell\Logs``
        - ``%PROGRAMDATA%\HyperShell\Config.toml``
    **User**
        - ``%APPDATA%\HyperShell\Library``
        - ``%APPDATA%\HyperShell\Logs``
        - ``%APPDATA%\HyperShell\Config.toml``
    **Local**
        - ``%HYPERSHELL_SITE%\Library``
        - ``%HYPERSHELL_SITE%\Logs``
        - ``%HYPERSHELL_SITE%\Config.toml``

|

**macOS**
    **System**
        - ``/Library/HyperShell``
        - ``/Library/HyperShell/Logs``
        - ``/Library/Preferences/HyperShell/config.toml``
    **User**
        - ``$HOME/Library/HyperShell``
        - ``$HOME/Library/HyperShell/Logs``
        - ``$HOME/Library/Preferences/HyperShell/config.toml``
    **Local**
        - ``$HYPERSHELL_SITE/Library``
        - ``$HYPERSHELL_SITE/Logs``
        - ``$HYPERSHELL_SITE/config.toml``

|

**Linux / POSIX**
    **System**
        - ``/var/lib/hypershell``
        - ``/var/log/hypershell``
        - ``/etc/hypershell.toml``
    **User**
        - ``$HOME/.hypershell/lib``
        - ``$HOME/.hypershell/log``
        - ``$HOME/.hypershell/config.toml``
    **Local**
        - ``$HYPERSHELL_SITE/lib``
        - ``$HYPERSHELL_SITE/log``
        - ``$HYPERSHELL_SITE/config.toml``

------

Runtime Package Resolution
--------------------------

|

.. include:: _include/config_pythonpath.rst

------

.. _config_params:

Parameter Reference
-------------------

|

.. include:: _include/config_param_ref.rst

------

.. _config_task_env:

Task Environment
----------------

|

.. include:: _include/config_task_env.rst

|

We also respect setting the following environment variables to force disable/enable
the use of colors in all console output.

``NO_COLOR``
    If this variable is set to anything but a blank string, all colors are disabled.
    See `no-color.org <https://no-color.org>`_ for details.

``FORCE_COLOR``
    If this variable is set to anything but a blank string, colors will be enabled
    regardless of whether `stdout` or `stderr` are a TTY.

------

.. _config_captured_output:

Captured Output
---------------

.. versionadded:: 2.10.0
   :pr:`131`

|

With ``--capture`` (and ``--monitor``), a client writes each task's standard output, standard error
and resource metrics to files of their own, and the task records where they are, so that
``hs info --stdout``, ``--stderr`` and ``--perf`` (and ``hs run``) can show them later from any host
that can reach them. A destination set by ``task.output`` (below) also turns capture on, for
``hs client``, ``hs cluster`` and ``hs relay`` alike, unless the command line asks for the merged
output streams instead: ``-o`` or ``-e`` given without ``--capture`` redirects every task's output to
one place, as before, and captures nothing. With neither, nothing is written.

**The spool.** A client always writes a task's files on its own host first, in the site's
``lib/task/`` directory, sharded by the last four hex digits of the task id, as in
``lib/task/9f/3a/<id>.out``. Two levels of 256 directories keep any one directory small even for
millions of tasks. The task's ``TASK_OUTPATH``, ``TASK_ERRPATH`` and ``TASK_CSVPATH`` name these
files while the client captures them (without capture they name the flat paths directly under
``lib/task/``, as before 2.10, which a task may write itself). With no destination the spool is the
output, and the task records these paths.

**A destination.** Set ``task.output`` to send each finished task's files somewhere else: a
directory on a shared filesystem, given as a ``file://`` URL or a plain absolute path. When the task
ends the client copies its files there, sharded the same way, and the task records the copy's path.
For one run, ``--capture -o DEST`` on ``hs client``, ``hs cluster`` or ``hs relay`` names the
destination instead, and ``task.output`` is then not read.

.. code-block:: toml

    [task]
    output = "file:///scratch/run/{group}/"

The value is a template, expanded for each task as a command template is, against the task's
arguments, with these named fields: ``{id}``, ``{attempt}``, ``{group}``, ``{client_host}``,
``{slot}`` and ``{slot_count}`` (see :ref:`templates <templates>`). A ``file://`` destination names
this host (``file:///path`` or ``file://localhost/path``).

A ``task.output`` that does not begin with a known scheme or ``/`` stops ``hs cluster``,
``hs client`` or ``hs relay`` before any task is submitted or run (exit status 3), naming where the
value came from; the same value given by ``-o`` is a usage error naming the option (exit status 2).
If a task's destination cannot be expanded, or a file cannot be stored, the client logs an error and
the task keeps its spool path: its output is never lost and its exit status is its own.

``hs cluster`` hands its destination to the clients it launches on their command line, as
``--capture -o DEST``, in every launch mode, so a client does not read a ``task.output`` of its own.
A client too old to take the option fails at launch rather than ignoring the destination.

The destination names its scheme as a URL does, and the task records a location of the same kind:

.. list-table::
    :header-rows: 1
    :widths: 20 40 40

    * - Scheme
      - Destination
      - Recorded on the task
    * - ``file://``
      - A directory on this host or a shared filesystem: ``file:///path/``, ``file://localhost/path/``
        or a plain absolute path. The files are sharded under it as in the spool.
      - The file's absolute path, as before 2.10. Read where it is; else from the reader's own
        ``lib/task/``; else streamed from the client's host over SFTP.
    * - ``s3://``
      - A bucket and prefix, ``s3://bucket/prefix/`` (the ``s3`` extra). See
        :ref:`object storage <config_captured_output_s3>`.
      - The object's URI, read from the store by any host with credentials.

``hs info --stdout``, ``--stderr`` and ``--perf``, and ``hs run``, read whatever location the task
records and print its bytes unchanged, so output that is not text comes back as it was written.
``hs wait`` shows a task through ``hs info``, the same way.

.. _config_captured_output_s3:

Object storage
^^^^^^^^^^^^^^

Set ``task.output`` to an ``s3://bucket/prefix/`` location to store the files on S3 or an
S3-compatible store. When a task ends, the client uploads each of its spooled files as
``<prefix>/<id>.out``, ``.err`` and ``.csv``, and the task records each object's URI;
``hs info`` and ``hs run`` read it straight from the store, from any host with credentials, without
SFTP. The ``s3`` extra (:ref:`installation <install>`) is needed wherever clients run, wherever the
output is read, and on the host where ``hs cluster`` or ``hs relay`` starts, which checks the
destination before it launches anything; without it, a command given an ``s3://`` destination does
not start.

.. code-block:: shell

    hs cluster tasks.in -N16 --launcher=srun --capture -o 's3://my-bucket/campaign/{group}/'

If an upload fails (no such bucket, access denied, the store out of reach), the client logs an
error naming the task and the location, and the task records its spool path, so ``hs info`` still
finds it on the client's host. The task's exit status is never changed, and the client goes on to
the next task. An upload holds its executor until it is done, within bounded timeouts and retries
(10 seconds to connect, 60 to read, three attempts per request); files above 8 MiB go in parts.

**Credentials and endpoint** come from the standard AWS configuration (``AWS_ACCESS_KEY_ID`` and
``AWS_SECRET_ACCESS_KEY``, ``AWS_PROFILE``, the shared configuration and credentials files, and so
on); HyperShell has no settings of its own for them. For an S3-compatible store set
``AWS_ENDPOINT_URL``. These variables must reach every client: a launcher has to pass the
environment through (``srun`` does by default; ``mpirun`` needs ``-x``), and over ``--ssh`` no
``AWS_`` variable is sent, so give the remote hosts an AWS configuration of their own. Some
pitfalls with S3-compatible stores and compute nodes:

- On a node without cloud credentials, the AWS libraries probe for instance metadata, which can
  stall each upload. Set ``AWS_EC2_METADATA_DISABLED=true``.
- Since boto3 1.36, requests carry checksums that some older S3-compatible stores reject. Set
  ``AWS_REQUEST_CHECKSUM_CALCULATION=when_required`` and
  ``AWS_RESPONSE_CHECKSUM_VALIDATION=when_required``.
- A store addressed by host name may need path-style addressing: ``addressing_style = path`` in the
  ``s3`` settings of the profile in the AWS configuration file.

HyperShell writes and reads the objects only: retention, versioning and cleanup of the bucket (and
of parts left by an interrupted multipart upload) are the bucket's policy.

.. _config_captured_output_retention:

Spool retention
^^^^^^^^^^^^^^^

By default a client keeps every spool file, even once its copy is stored at the destination, as
releases before 2.10 kept every captured file. Set ``task.spool_keep`` to free the spool as the
client goes: the client then keeps the spool files of only that many tasks, the newest, and removes
the rest.

.. code-block:: toml

    [task]
    output = "s3://my-bucket/campaign/{group}/"
    spool_keep = 0

A spool file is removed only when all of these hold: the task's file was stored somewhere other
than the spool itself, the client has handed the task's results (with the stored location) to the
server, and the stored copy exists at that moment. With ``0``, each task's spool files go as soon as
its results are handed over: the usual choice under ``s3://``, where the spool is only a staging
area. Confirming the copy is a ``HeadObject`` request, which needs ``s3:GetObject`` as well as the
``s3:PutObject`` the upload needs; a client with write access alone keeps every spool file and logs
a warning for each (see :ref:`security <security>`). Without a destination the spool is the output,
and nothing is ever removed.

The count is kept by each client process: a client that exits leaves the files it still keeps, and
a file whose upload failed stays, since its task records the spool path. A client launched by
``hs cluster`` reads ``task.spool_keep`` from its configuration files or its environment, like any
other key; only the destination is handed to it on its command line.

Relays
^^^^^^

A relay's site clients capture output when the relay has ``task.output`` set, or is given
``--capture`` (with ``-o DEST``, that destination instead), and store it there; the relay hands them
the destination as ``--capture -o DEST``. The upstream rows record those locations, so a destination
both sides reach (such as an ``s3://`` location) makes output that ran at a site readable upstream.
See :ref:`captured output at a site <cli_relay_output>`.

Compatibility
^^^^^^^^^^^^^

Rows written by earlier releases hold flat paths (``lib/task/<id>.out``); they are read where they
are, as before, and nothing is moved or re-sharded. The converse does not hold: ``hs info`` of a
2.9 release cannot read a sharded spool path or an ``s3://`` location written by 2.10, so read
2.10 output with 2.10. A client of an earlier release launched by a 2.10 ``hs cluster`` or relay
that has a destination does not start: it refuses ``--capture -o`` together, so the launch fails
(``hs cluster`` exits 5) rather than the destination being dropped.

------

Signals
-------

|

HyperShell traps the following UNIX signals (does not apply on Microsoft Windows).

.. include:: _include/signals.rst

|
