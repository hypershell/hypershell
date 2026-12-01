``SIGUSR1``
    Sending the ``SIGUSR1`` signal will trigger the schedulers to halt and begin
    shutdown procedures. On the client side, this means that all current tasks
    (and any in the local queue) will be allowed to complete, but the system will
    drain and shutdown at the completion of these tasks.

    An autoscaling cluster (``hs cluster --autoscaling``) launches no further
    client once it receives the signal, and a server autoscaling with relay
    sites (``hs server --autoscaling``) publishes no new client targets to its
    relays. The clients and relays connected finish the tasks they hold and
    those already staged for them, and disconnect; a relay that reports no
    site client on a heartbeat after the signal is told it is retired, and ends
    as a retired relay does. A client the cluster launched before the signal
    and still starting is waited for: it connects, is told to shut down, and
    exits. The cluster waits a few seconds
    for the client processes it launched to exit, and the process exits with
    status 0, also when no client or relay ever connected.

    The time this takes is bounded by the work handed out before the signal:
    the longest remaining work of any one client, which is the sum of the
    remaining runs of the tasks it holds and has staged, run on its task
    threads (each capped by its walltime, ``-W``, when one is set), plus the
    start-up of a client launched before the signal and not yet connected
    (including its ``--delay-start``), plus one eviction period
    (``server.evict``) for a client or relay that stops beating, plus two relay
    heartbeat periods (``relay.upstream.heartrate``) for an idle relay, one to
    report that it holds no site client and one to learn it is retired, plus a
    few seconds to exit. A caller that needs a hard limit sends ``SIGUSR1``,
    waits its own grace period, and then sends ``SIGTERM``.

    .. versionchanged:: 2.9.1
       An autoscaling cluster or server exits once its clients and relays have
       drained.

``SIGUSR2``
    Sending the ``SIGUSR2`` signal implies the same, but on the client side will
    set a flag to send local interrupts to tasks to come down faster. As described
    in the previous release with regard to the ``task.timeout`` feature, we send
    ``SIGINT``, ``SIGTERM``, and ``SIGKILL`` in an escalating fashion to halt
    running tasks.

``SIGHUP``
    Sending the ``SIGHUP`` signal triggers an immediate rotation of the process's
    log file, when file-based logging is enabled. This is the conventional way to
    rotate logs on demand from an external tool. See the :ref:`logging <logging>` section.