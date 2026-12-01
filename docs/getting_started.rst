.. _getting_started:

Getting Started
===============


Installation
------------

`HyperShell` is built on Python and can be installed from the Python package index using ``pip``.
It is recommended however to isolate the application within its own virtual environment and only expose
the top-level entry point *script* on your `PATH`. The well-known `uv <https://docs.astral.sh/uv/>`_
utility handles all of this nicely for unprivileged users installing for themselves.

See the :ref:`installation <install>` guide for more options and additional notes and
recommendations, including package `extras` for PostgreSQL, UUIDv7, etc.


.. tab:: uv

    .. code-block:: shell

        uv tool install hypershell

.. tab:: pipx

    .. code-block:: shell

        pipx install hypershell

.. tab:: homebrew

    .. code-block:: shell

        brew tap hypershell/tap
        brew trust hypershell/tap
        brew install hypershell


-------------------

Features
--------

|

**Simple, Scalable**

Take a listing of shell commands and process them in parallel.
In this example, we use the ``-t`` option to specify a template for the input arguments
which are not fully formed shell commands. Larger workloads will want to use a database
for managing tasks and scheduling. Without having configured the database the program
will manage tasks entirely within memory.

.. admonition:: Hello World
    :class: note

    .. code-block:: shell

        seq 4 | hsx -t 'echo {}'

    .. collapse:: Output

        .. code-block:: none

            WARNING [hypershell.server] No database configured - automatically disabled
            0
            1
            2
            4

|

Scale out to remote servers with SSH and even define *groups* in your configuration file.
By default, all command `stdout` and `stderr` are joined and written out directly.
Capture individual task `stdout` and `stderr` with ``--capture``.
Set the :ref:`logging <logging>` level to ``INFO`` to see each task start or ``DEBUG`` to
see additional detail about what is running, where, and when.

.. admonition:: Distributed Cluster over SSH
    :class: note

    .. code-block:: shell

        hsx tasks.in -N16 --ssh-group=xyz --capture

    .. collapse:: Logs

        .. code-block:: none

            2022-03-14 12:29:19.659 a00.cluster.xyz   INFO [hypershell.client] Running task (5fb74a31-fc38-4535-8b45-c19bc3dbedee)
            2022-03-14 12:29:19.665 a01.cluster.xyz   INFO [hypershell.client] Running task (c1d32c32-3e76-48e0-b2c3-9420ea20b41b)
            2022-03-14 12:29:19.668 a02.cluster.xyz   INFO [hypershell.client] Running task (4a6e19ec-d325-468f-a55b-03a797eb51d5)
            2022-03-14 12:29:19.671 a03.cluster.xyz   INFO [hypershell.client] Running task (09587f55-4b50-4e2b-a528-55c60667b62a)
            2022-03-14 12:29:19.674 a04.cluster.xyz   INFO [hypershell.client] Running task (1336f778-c9ab-4111-810e-229d572be62e)

|

Use the provided launcher on HPC clusters to bring up workers within your job allocation.
Specify which program to use with the ``--launcher`` option. Achieve higher throughput by
aggregating tasks in bundles with ``-b``, ``--bundlesize``. Add a database configuration to
allow for retries with ``-r``, ``--max-retries``. Using a negative value for ``--delay-start``
causes the remote clients to sleep some random interval up to that value, given in seconds or
with units (e.g., ``--delay-start=-60`` or ``--delay-start=-1m``). In this example we stagger
the launch process over one minute.

.. admonition:: Distributed Cluster over Slurm
    :class: note

    .. code-block:: shell

        hsx tasks.in -N128 -b128 --launcher=srun --max-retries=2 --delay-start=-60 >task.out

    .. collapse:: Logs

        .. code-block:: none

            2022-03-14 12:29:19.659 a00.cluster.xyz   INFO [hypershell.client] Running task (5fb74a31-fc38-4535-8b45-c19bc3dbedee)
            2022-03-14 12:29:19.665 a01.cluster.xyz   INFO [hypershell.client] Running task (c1d32c32-3e76-48e0-b2c3-9420ea20b41b)
            2022-03-14 12:29:19.668 a02.cluster.xyz   INFO [hypershell.client] Running task (4a6e19ec-d325-468f-a55b-03a797eb51d5)
            2022-03-14 12:29:19.671 a03.cluster.xyz   INFO [hypershell.client] Running task (09587f55-4b50-4e2b-a528-55c60667b62a)
            2022-03-14 12:29:19.674 a04.cluster.xyz   INFO [hypershell.client] Running task (1336f778-c9ab-4111-810e-229d572be62e)


|

**Flexible**

One of several novel features of `HyperShell`, is the ability to independently
stand up the *server* on one machine and then connect to that server using a *client* from
a different environment.

Start the server with a bind address of ``0.0.0.0`` to allow remote connections.
The server schedules tasks on a distributed queue, protected by a private *key* that every client
must hold. Give the key in the ``HYPERSHELL_SERVER_AUTH`` environment variable, as below, or as
``server.auth`` in a configuration file. ``export`` is a shell builtin, so the key is on no process's
command line, where every user on the host could see it.

.. versionchanged:: 2.9.0
   :pr:`104`: a key on the command line is refused; the server and its clients take it from the
   environment or a configuration file.

.. admonition:: Server
    :class: note

    .. code-block:: shell

        export HYPERSHELL_SERVER_AUTH='<AUTHKEY>'
        hs server --forever --bind '0.0.0.0'


Connect to the running server from a different host (even from a different platform, e.g., Windows).
You can connect with any number of clients from any number of hosts. The separate client connections
will each pull tasks off the queue asynchronously, balancing the load.

.. admonition:: Client
    :class: note

    .. code-block:: shell

        export HYPERSHELL_SERVER_AUTH='<AUTHKEY>'
        hs client --host '<HOSTNAME>' --capture

|

**Dynamic**

Individual task metadata is exposed to tasks as environment variables. For example, ``TASK_ID`` provides
the UUID for the task, and ``TASK_SUBMIT_TIME`` records the date and time the task was submitted.
For resource-sensitive workloads, ``TASK_SLOT`` is the task's zero-based execution slot (``0 .. N-1``
for a client running ``N`` tasks in parallel) and ``TASK_SLOT_COUNT`` is that total ``N`` — enough to
pin each task to a non-colliding share of the node's cores or GPUs.

Any environment variable defined with the ``HYPERSHELL_EXPORT_`` prefix will be injected into
the environment of each task, *sans prefix*.

Use ``-t`` (short for ``--template``) to expand a template; ``{}`` can be used to insert the incoming
task arguments (alternatively, use ``TASK_ARGS``). Be sure to use single quotes to delay the variable
expansion. Many meta-patterns are supported (see full overview of :ref:`templates <templates>`):

* File operations (e.g., the basename ``'{/}'``)
* Slicing on whitespace (e.g., first ``'{[0]}'``, first three ``'{[:3]}'``, every other ``'{[::2]}'``)
* Sub-commands (e.g., ``'{% dirname @ %}'``)
* Lambda expressions in *x* (e.g., ``'{= x + 1 =}'``)
* Execution slot for resource pinning (e.g., ``'{slot}'``, ``'{slot_count}'``)

.. admonition:: Templates
    :class: note

    .. code-block:: shell

        hsx tasks.in -N12 -t './some_program.py {} >outputs/{/-}.out'

.. admonition:: Pin resources per task slot
    :class: note

    Give each concurrent task a distinct slice of the node — a CPU core:

    .. code-block:: shell

        hsx tasks.in -N4 -t 'taskset -c {slot} ./simulate {}'

    ...or a GPU for accelerator workloads:

    .. code-block:: shell

        hsx tasks.in -N4 -t 'CUDA_VISIBLE_DEVICES={slot} python train.py {}'

.. versionadded:: 2.9.0
   ``TASK_SLOT``, ``TASK_SLOT_COUNT`` and the ``{slot}`` and ``{slot_count}`` patterns
   (:pr:`52`).

Capturing `stdout` and `stderr` is supported directly in fact with the ``--capture`` option.
Each *client* spools the files on its own host; set ``task.output`` to store them on a shared
filesystem or in object storage instead, which also turns capture on (or give the destination for
one run with ``--capture -o``; see :ref:`Captured Output <config_captured_output>`).

.. versionchanged:: 2.10.0
   :pr:`131`: captured files are spooled in sharded directories and may be stored at a destination; a
   destination set by ``task.output`` turns capture on.

See the full documentation for environment variables under :ref:`configuration <config>`.

Add arbitrary tags to one or whole collections of tasks to track additional context.

.. admonition:: Include user-defined tags
    :class: note

    .. code-block:: shell

        hs submit tasks.in --tag prod instr:B12 site:us-west-1 batch:12

    .. collapse:: Logs

        .. code-block:: none

            INFO [hypershell.submit] Submitted 20 tasks

Tasks can also come from a structured JSON plan. With ``--from-json`` each task object's
keys become named ``{key}`` template fields (and task tags), so a plan produced by another
tool can be executed directly without an intermediate flat task file.

.. admonition:: Submit from a JSON plan
    :class: note

    .. code-block:: shell

        hsx --from-json plan.json@chunks -N8 \
            -t 'process_data --region {seqid}:{start}-{end} --id {chunk_id} -o out/{chunk_id}.tsv'

    Where ``plan.json`` contains a ``chunks`` list of task objects, e.g.
    ``{"chunk_id": "chunk_001", "seqid": "Chr1", "start": 1, "end": 5000000}``. The value is
    ``FILE[@path]``; the optional dotted ``path`` locates the list within the document.

.. versionadded:: 2.9.0
   ``--from-json`` (:pr:`48`).

|