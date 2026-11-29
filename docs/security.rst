.. _security:

Security
========

|

Overview
--------

*HyperShell* runs arbitrary shell commands on every machine that connects to its task
queue. A *HyperShell* deployment is therefore only ever as secure as the network it operates
on and the authentication material that gates it. This document describes the security
architecture, the cryptographic protections built into the queue transport, and the recommended
deployment patterns for trusted networks, public-internet exposure, and Kubernetes.

The two security primitives users need to understand are:

* a shared **authentication key** that both server and clients must hold to participate in
  the queue, and
* an **end-to-end TLS layer** that protects every byte of queue traffic on the wire.

Both are enabled by default and configured so that the most common deployment scenario — a
single-host ``LocalCluster`` — works out of the box with no operator action required.

-------------------

Architecture
------------

|

.. _security_components:

Components
^^^^^^^^^^

.. versionchanged:: 2.9.0
   :pr:`76`: the server process serves the queues itself, with no separate manager process.

*HyperShell* is built on Python's :class:`multiprocessing.managers.BaseManager` infrastructure,
serving threading :class:`queue.Queue` objects from within the server process. The runtime
decomposes into three roles:

* **Submit** ingests shell commands from ``stdin`` or files and writes them to the database
  (SQLite or PostgreSQL) with stable UUIDs.

* **Server** pulls pending tasks from the database, stages them for dispatch, and exposes four
  queues and a dispatch service to clients via RPC over TCP. The server process itself accepts
  and handles these connections (there is no separate manager process):

  * ``scheduled`` — tasks staged for dispatch
  * ``completed`` — results returned from clients
  * ``heartbeat`` — periodic liveness reports from clients
  * ``confirmed`` — explicit acknowledgement of received bundles

* **Client** connects to the server and, whenever it is ready for work, requests a bundle of
  tasks, which the server answers from the tasks staged for the client's zone. It spawns shell
  subprocesses and returns results on the ``completed`` queue.

  .. versionchanged:: 2.9.0
     :pr:`78`: a client requests each bundle from the server instead of pulling it from the
     ``scheduled`` queue.

The ``cluster`` command (``hsx``) composes the three roles in a single process group for
local-only or SSH-distributed workflows.

|

Threat Model
^^^^^^^^^^^^

Because tasks are arbitrary shell commands, the queue must be treated as a privileged
channel:

1. **Arbitrary code execution.** Any party able to enqueue a task can run it on every
   connected client. Connection authentication is therefore the primary security control,
   not an optional convenience.

2. **Data exposure.** Task definitions, exit status, timing, and heartbeat data travel
   through the queue. Task ``stdout`` and ``stderr`` do *not* — they are written to disk
   on the client and stored where ``task.output`` names (a shared filesystem, or an
   ``s3://`` location), and read on demand when the operator runs ``hs info --stdout`` or
   similar: from that location, or over SFTP via
   :class:`~hypershell.core.remote.SSHConnection` for a file left on the client's host
   (see :ref:`Captured Output <config_captured_output>`). Without transport encryption, the
   metadata that *does* flow over the queue (including the authentication handshake) is
   readable on the wire.

3. **Active network attacks.** Unencrypted traffic is vulnerable to man-in-the-middle
   modification, command injection, and replay. With encryption but no peer authentication,
   it is vulnerable to active impersonation.

4. **Rogue clients.** A client that holds the auth key can join the queue and pull tasks;
   a stolen key effectively grants full task-execution privileges on every node the client
   can reach.

5. **Denial of service.** Neither connection flooding nor application-level resource
   exhaustion is mitigated by cryptography. A TLS queue server closes a connection that does not
   complete its TLS handshake within ``server.tls.handshake`` (default 30 seconds), and keeps
   accepting other clients meanwhile. Beyond that the queue transport imposes no frame-size cap
   or connection limit of its own (see the Built-in TLS *Limitations* below),
   so DoS resistance must come from firewall and rate-limit controls at the network layer.

   .. versionchanged:: 2.9.0
      :pr:`108`: a TLS queue server closes a connection that does not complete its handshake within
      ``server.tls.handshake``.

The defenses below address (1)–(3) directly and partially address (4). DoS mitigation is
provided at the network perimeter, not by the queue transport.

-------------------

.. _builtin-tls:

Built-in TLS
------------

|

Overview
^^^^^^^^

*HyperShell* speaks TLS natively for its queue transport. There is no external middleware
(``stunnel``, ``nginx``, sidecar) required — the listener, the connect path, and every
per-proxy RPC opened by :class:`multiprocessing.managers.BaseProxy` are wrapped with TLS
automatically when enabled. The implementation lives in :mod:`hypershell.core.tls` and
:mod:`hypershell.core.queue`.

TLS is **enabled by default**. The default configuration is designed so that a fresh install
on a single host can run ``hsx`` without any operator intervention: certificates are
generated on first start, the client trusts the same certificate file via a shared
filesystem path, and the queue proceeds over an encrypted, authenticated channel.

|

How It Works
^^^^^^^^^^^^

A dedicated serializer key, ``'hypershell-tls'``, is registered in
:data:`multiprocessing.managers.listener_client` and points to a TLS-aware listener/client
pair (:class:`hypershell.core.queue.SecureListener` and
:func:`hypershell.core.queue.secure_client`). Whenever a manager is constructed with this
serializer, every byte on the wire — the initial handshake, the BaseManager challenge/
response, every per-proxy RPC, and every server-side accept — transparently routes through
TLS.

The :class:`hypershell.core.queue.SecureManager` class selects this serializer when an active
:class:`hypershell.core.tls.TLSConfig` is supplied. If TLS is disabled (or no configuration
is found), ``SecureManager`` selects the ``'hypershell-plain'`` serializer instead. Its pair is
a cleartext listener and client, with ``TCP_NODELAY`` set on each TCP connection where the
platform allows it, so cleartext deployments remain supported for constrained environments.

On both pairs the message framing (a length prefix on each message) and the authentication
handshake are those of a stock ``BaseManager``. Each message inside that framing — every request,
reply and proxy reference — is encoded by *HyperShell*'s own codec, as JSON over a closed set of
plain values (see :ref:`Limitations <security-limitations>`, item 2); neither end ever unpickles
what its peer sends.

|

Authentication Key
^^^^^^^^^^^^^^^^^^

Independent of TLS, the queue gates connections with a shared authentication key. The key
is never sent over the queue socket. It is used directly (ASCII-encoded) as the key for the
standard multiprocessing handshake — an HMAC challenge/response with a fresh per-connection
nonce — so the secret itself never crosses the queue transport:

.. code-block:: python

    authkey = config.server.auth.encode('ascii')

An eavesdropper on the queue transport cannot recover the auth string from the handshake and
cannot forge a valid response without it, and the per-connection nonce precludes replay of a
captured exchange. This holds against a passive observer, and against an active attacker only
once the TLS peer has been verified (via ``cafile`` + ``servername`` or a pinned
``fingerprint``). The handshake is not cryptographically bound to the TLS channel, so in
``insecure`` mode — where the peer is not authenticated — an active man-in-the-middle can
relay the challenge/response. Verify the peer, and do not use ``insecure`` mode on untrusted
networks, so the key is exchanged only with the intended server.

For ``LocalCluster``, ``RemoteCluster``, ``SSHCluster``, and autoscaling invocations,
*HyperShell* generates a fresh random key for every invocation via ``secrets.token_hex(64)``,
scoped to that single cluster lifetime; the operator never sees or configures it. For
standalone ``hs server`` / ``hs client`` deployments, the operator supplies the key in the
``HYPERSHELL_SERVER_AUTH`` environment variable or as ``server.auth`` in the configuration (or its
``auth_env`` and ``auth_eval`` forms). ``hs server``, ``hs client`` and ``hs submit`` take no key
on their command lines, which a process listing shows to every user on the host: a key given to one
of them there is refused with a usage error that does not repeat it, and the command does nothing
else.

.. versionchanged:: 2.9.0
   :pr:`104`: a key on the command line is refused; ``hs server``, ``hs client`` and ``hs submit``
   take it from the environment or the configuration.

To keep the shared secret meaningful, ``hs server`` **refuses to start** with the built-in
placeholder key and enforces a minimum key policy: the key must be at least 16 characters and
drawn from ``[A-Za-z0-9._+/=-]`` (which admits hex, URL-safe tokens, and standard Base64). The
key generators used in the deployment guides below satisfy this policy.

.. admonition:: How cluster launches hand the key to their clients
    :class: note

    When ``hs cluster`` starts its clients as separate processes (``--launcher``, ``--mpi``,
    ``--autoscaling`` and ``--ssh``), the per-invocation key is on no command line, either on
    the launching host or on the client hosts. Every client reads its key from the
    ``HYPERSHELL_SERVER_AUTH`` environment variable (or the configuration), and the launch
    delivers it there.

    * **Launcher modes** (``--launcher``, ``--mpi`` and ``--autoscaling``). The launcher is
      started with the key in its environment, and must pass that environment through to the
      clients it starts. ``srun`` (with its default ``--export=ALL``), MPICH, Intel MPI and
      Flux do. Only when the launcher is one Open MPI may provide does the launch also ask
      Open MPI to forward the variable to remote ranks, by name: through
      ``OMPI_MCA_mca_base_env_list``, keeping names already set there, or, if the launcher's
      arguments already hold ``-x`` (also written ``--x``, or either with ``=``; Open MPI 4
      does not accept ``-x`` together with that parameter), by adding
      ``-x HYPERSHELL_SERVER_AUTH``. That is ``--mpi``, or a ``--launcher`` whose first word
      has the base name ``mpirun``, ``mpiexec``, ``orterun`` or ``prterun``, or ``mpirun`` or
      ``mpiexec`` with a dotted suffix, such as Debian's ``mpirun.openmpi`` (an MPICH name
      such as ``mpiexec.hydra`` matches too; MPICH ignores the Open MPI parameter). Only the
      first word counts: ``srun mpirun`` gets neither, as do ``srun``, any other launcher,
      and ``--autoscaling`` with no launcher. If such a launcher needs Open MPI to forward
      the variable, add ``-x HYPERSHELL_SERVER_AUTH`` (the name only) to ``--launcher``. A
      launcher set to drop the environment, such as ``srun --export=NONE``, leaves its
      clients without the key, so they cannot authenticate. The launched environment holds no
      other key variable (see below), so however the key was given to ``hs cluster``, the key
      the launch sets is the only one its clients see.
      Such a client exits with a ``CRITICAL`` error that names ``HYPERSHELL_SERVER_AUTH`` and
      the launcher not passing the environment as the likely cause. With TLS on, where the
      dropped environment also held the client's TLS settings, the client fails to verify the
      server's certificate before it authenticates; when it has no key either, that error
      names the same likely cause.

    * **SSH** (``--ssh``). The key travels on the ssh channel's standard input. On each remote
      host a short POSIX ``sh`` step reads it into ``HYPERSHELL_SERVER_AUTH`` using shell
      builtins, exports it, and replaces itself with the client, so the key is on no command
      line there either. With ``--env``, the other ``HYPERSHELL_*`` variables of the launching
      environment are still passed on ssh's command line, one ``NAME=value`` word each, with
      the value quoted for a POSIX shell, so a POSIX login shell on the remote host reads back
      exactly that value, and no value can run into another word. Every key variable is left out by name before any
      word is built, so none is among them, whatever the other values hold. (A name that
      is not a valid shell variable name is left out too, with a warning.) The launch owns ssh's standard input and always passes ``-T``, so no remote
      terminal is allocated. A ``-t`` or ``-tt`` in ``--ssh-args`` or ``ssh.args``
      therefore has no effect on client launches, and a bare ``-n`` there is dropped with a
      warning. If no key arrives, for example because a wrapper around ``ssh`` closes its
      standard input, the remote step prints a message naming ``HYPERSHELL_SERVER_AUTH`` and
      ssh's standard input, and exits before any client starts.

    The key is also redacted from *HyperShell*'s own launch logs, at every level.

    A key variable is any form of ``server.auth`` or ``relay.upstream.auth`` that the
    configuration reads from the environment (``HYPERSHELL_SERVER_AUTH``, its ``_ENV`` and
    ``_EVAL`` forms, and the same for ``HYPERSHELL_RELAY_UPSTREAM_AUTH``): key variables are
    recognised by the matcher wherever *HyperShell* handles them by name.

    .. versionchanged:: 2.9.0
       :pr:`113`: key variables and relay variables are recognised by the matcher wherever
       *HyperShell* handles them by name.

    Tasks run with their client's environment, except that the client passes no key variable
    to them, and takes ``HYPERSHELL_SERVER_AUTH`` out of
    ``OMPI_MCA_mca_base_env_list`` (keeping any other names, and dropping the variable if none
    is left). The client runs the shell commands of ``{% %}`` template patterns, once per
    task, with that same environment. So, whatever the launch mode, neither a task's
    environment nor a ``{% %}`` command's holds the key or the Open MPI entry the launch set,
    unless the configuration gives it explicitly. This keeps the key out of an environment
    that a task dumps or logs by accident. It does not hide the key from task code that looks
    for it: a task runs as the same user as its client, and that user can generally read the
    client's environment. This applies to clients from this release on; an older client under
    a newer launcher still passes its environment to its tasks unchanged.

    A task can be given the key in two explicit ways:

    * An ``[export]`` entry for ``HYPERSHELL_SERVER_AUTH`` (or a
      ``HYPERSHELL_EXPORT_HYPERSHELL_SERVER_AUTH`` variable) hands every task a key the
      operator holds, such as the key of a hand-started ``hs server``. Its values are taken
      literally, so it cannot carry the key an ``hs cluster`` run mints, which no one is shown.
    * A ``{= =}`` lambda pattern is Python evaluated, with ``os`` exposed, in the process that
      expands the template, so ``os.environ`` there is that process's own environment. For a
      client that ``hs cluster`` starts as a process of its own (through a launcher, ``--mpi``,
      ``--ssh`` or autoscaling), that includes ``HYPERSHELL_SERVER_AUTH``; under the default
      local mode it holds the variable only if the environment that started ``hs cluster`` set
      it (see :ref:`templates <templates>`). A template that reads it does so on purpose.

    A task that runs a nested ``hs cluster`` needs neither: that run mints its own key for
    its own server and clients.

    A directly configured ``server.auth`` is stored in plaintext in the config file and printed
    verbatim by ``hs config get``; prefer the ``_eval`` / ``_env`` suffixes (see below) to
    keep the secret out of the file.

|

Auto-generated Certificates
^^^^^^^^^^^^^^^^^^^^^^^^^^^

The first time a server starts with TLS enabled and ``cert``/``key`` set to ``'<auto>'``,
*HyperShell* generates a self-signed RSA-3072 certificate covering the local FQDN, the short
hostname, ``localhost``, ``127.0.0.1``, and ``::1`` and writes the materials under the
site library directory:

* **Linux / POSIX:** ``$HOME/.hypershell/lib/tls/server.crt`` and ``server.key``
* **macOS:** ``$HOME/Library/HyperShell/tls/server.crt`` and ``server.key``
* **Windows:** ``%APPDATA%\HyperShell\Library\tls\server.crt`` and ``server.key``

The private key is written with mode ``0600`` (owner-only) and the certificate with mode
``0644``. The SHA-256 fingerprint is logged at ``INFO`` level when the certificate is
generated so the operator can paste it into the client configuration of a remote node or
pin it via ``server.tls.fingerprint``.

Subsequent server starts find the existing materials and reuse them — the operation is
idempotent. Delete the two files to force regeneration (for example, after the hostname
changes).

|

Configuration
^^^^^^^^^^^^^

TLS is configured under the ``[server.tls]`` namespace in the *HyperShell* TOML config:

.. code-block:: toml

    [server.tls]
    enabled     = true              # default
    cert        = "<auto>"          # path to server cert, or '<auto>'
    key         = "<auto>"          # path to server key, or '<auto>'
    cafile      = "<auto>"          # trust anchor; '<auto>' = server's own cert (single-host / shared-FS)
    fingerprint = "<none>"          # 'SHA256:AB:CD:...' pin (overrides cafile verification)
    insecure    = false             # disable peer verification entirely (logs a warning)
    min_version = "TLSv1.2"         # or 'TLSv1.3'
    ciphers     = "<none>"          # OpenSSL cipher string
    servername  = "<none>"          # SNI / hostname check override

Every key is also exposed via environment variables with the standard ``HYPERSHELL_`` prefix
and the same precedence as other settings (CLI > environment > local config > user config >
system config > defaults):

.. code-block:: shell

    HYPERSHELL_SERVER_TLS_ENABLED=true
    HYPERSHELL_SERVER_TLS_CERT=/etc/hypershell/tls/server.crt
    HYPERSHELL_SERVER_TLS_KEY=/etc/hypershell/tls/server.key
    HYPERSHELL_SERVER_TLS_CAFILE=/etc/hypershell/tls/ca.crt
    HYPERSHELL_SERVER_TLS_FINGERPRINT=SHA256:AB:CD:EF:...

|

Peer Verification Modes
^^^^^^^^^^^^^^^^^^^^^^^

The client side of every connection decides how to validate the server certificate. Four
modes are supported, in decreasing strength:

* **CA verification** — set ``cafile`` to a trust anchor file (PEM bundle) **and**
  ``servername`` to the expected hostname. The client validates the chain against that
  anchor (:class:`ssl.CERT_REQUIRED`) and checks that the certificate matches the expected
  name (SNI / SAN check). This is the recommended mode for multi-host deployments with
  operator-managed PKI. ``servername`` is required for server-identity verification, not an
  optional extra: with ``cafile`` set but ``servername`` unset, the client verifies only that
  the certificate chains to the anchor and does **not** check which host presented it, so any
  certificate issued by that anchor — from any host — is accepted. Always set ``servername``
  on untrusted networks.

* **Fingerprint pinning** — set ``fingerprint`` to the server's
  ``SHA256:AB:CD:...`` digest. The client completes the TLS handshake without CA
  validation and rejects the connection if the post-handshake fingerprint does not match.
  Use this when the operator already trusts the server out-of-band and wants minimal
  configuration — typical for self-signed certificates and small clusters.

* **System CA bundle** — leave ``cafile``, ``fingerprint``, and ``insecure`` all unset.
  The client loads the platform's default CA store and requires hostname verification.
  Use this with a real public-CA-issued certificate (e.g., Let's Encrypt).

* **Insecure mode** — set ``insecure = true``. The handshake completes but the peer
  identity is not authenticated. The transport is still encrypted, but with no peer
  verification an active man-in-the-middle can impersonate the server and relay the auth-key
  handshake (which is not bound to the TLS channel). Suitable only for transient local
  debugging on a trusted host; logs a warning on every connection. Do not use it on untrusted
  networks.

When both ``cafile`` and ``fingerprint`` are set, ``fingerprint`` takes precedence and
``cafile`` is ignored.

A `cluster` tells the clients it launches, and a `relay` its site clients, which address to dial:
its bind address, this host's own name when it binds every interface, or the address given by
``--advertise`` (or ``server.advertise``; for a `relay`, ``relay.advertise``, since
``server.advertise`` does not reach a relay). That address must be one the client's certificate
check accepts. With the system CA bundle, clients check the certificate against the address they
dial, so advertise a name the certificate carries, or set ``servername``. With CA verification the
certificate is checked against ``servername`` instead, and fingerprint pinning checks no name.

.. versionadded:: 2.9.0
   ``--advertise`` and ``server.advertise`` (:pr:`107`); ``relay.advertise`` (:pr:`116`).

|

.. _security-limitations:

Limitations
^^^^^^^^^^^

Understanding these properties matters most for deployments on untrusted networks.

1. **No mutual TLS.** Clients are not required to present certificates. The shared
   authentication key authenticates the *client* to the server; TLS authenticates the
   *server* to the client. There is no certificate-based client identity.

2. **Closed RPC vocabulary.** The queue is built on Python's multiprocessing managers, but its
   messages are not pickled. Each end decodes every message it receives into a small, closed set
   of plain values — ``None``, booleans, numbers, text, bytes, tuples, lists, text-keyed
   dictionaries, the manager's object references, and the two queue exceptions (empty and full)
   and remote errors — and refuses anything else: a message outside that set closes its
   connection (a server logs one warning naming the peer and goes on serving its other
   clients; a client stops with a version error). A server refuses in the same way a connection
   whose first request is not one of the manager's public requests, under any interpreter flags. A
   client also stops with a version error at a server that offers any method outside its own lists
   of the queue's methods. Neither end
   unpickles bytes its peer sends, and a client builds its proxies from its own method lists, so
   neither can make the other run code through the transport itself.

   This bounds what a peer can do, without making it trustworthy. A party that holds the key and
   reaches the server — or, in ``insecure`` mode, an active man-in-the-middle — can still call the
   operations the queue exposes: put tasks on the queue, take tasks from it, and report results.
   A server (or whoever can act as one) still hands its clients the commands they run. The
   vocabulary gives no per-peer identity beyond the one shared key, does not bind authentication to
   the TLS channel, adds no transport-level denial-of-service controls (item 4), and does not make
   a client safe against a compromised server's commands. Keep the key secret, keep peer
   verification enabled, and treat every host that holds the key as inside the trust boundary.

   .. versionchanged:: 2.9.0
      :pr:`123`: the queue's messages are encoded as a closed vocabulary of plain values, no longer
      pickled. A server or client of 2.9.0a10 or later cannot connect to one of 2.9.0a9 or earlier,
      in either direction: a newer server logs one warning naming the older peer, which exits at
      once with a message naming the version mismatch; a newer client, relay or ``hs submit`` exits
      at once with one error naming the older server's framing. Run matching versions on every host.
      A client builds its proxies from its own method lists and stops with a version error at a
      server that offers any other method. :class:`hypershell.core.queue.SecureManager` accepts only
      its own two serializers. The client-side refusals above belong to HyperShell's own queue
      client: code that uses ``SecureManager`` directly as a client should register each type with
      an explicit proxy type and list of methods.

3. **Self-signed by default; single-leaf trust.** The auto-generated certificate is
   self-signed (not chained to a public CA), valid for ten years, and has no revocation path;
   the private key is written to the site directory unencrypted and owner-only (``0600``), as
   is normal for an unattended service. With ``cafile = '<auto>'`` the client trusts that exact
   certificate as its own anchor, resolved per host — so this works out of the box only on a
   single host or a shared filesystem. A standalone remote client must be given the server's
   certificate or its pinned ``fingerprint`` out of band; otherwise it trusts its own
   auto-generated certificate and the handshake to the real server fails (do not work around
   this with ``insecure`` mode). Rotating the auto-generated certificate requires
   redistributing the new certificate or fingerprint to clients.

4. **No transport-level DoS controls.** Beyond a deadline on the TLS handshake, the queue sets no
   inbound frame-size cap, and no limit on concurrent connections or worker threads. A TLS queue
   server closes a connection that has not completed its TLS handshake within
   ``server.tls.handshake`` (default 30 seconds) counted from when it was accepted, whatever the
   peer sends meanwhile, and keeps accepting other clients while handshakes are pending. A peer
   that reaches the listener — including a slow peer that stalls before authenticating — can
   consume server resources, and failed authentication/handshake attempts are handled by the
   underlying multiprocessing layer without surfacing in *HyperShell*'s logs, except that a
   connection closed at the handshake deadline is logged. Denial-of-service
   protection must come from the network layer (see the deployment guides).

   .. versionchanged:: 2.9.0
      :pr:`108`: the ``server.tls.handshake`` deadline.

5. **IPv4 only.** The built-in TLS queue listener binds ``AF_INET`` (IPv4). On IPv6-only or
   IPv6-preferred networks, clients must reach the server over an IPv4 address.

6. **No pre-shared-key TLS.** PSK would be a natural fit for the shared-secret model but
   is only available in Python 3.13+; *HyperShell* supports 3.9+.

-------------------

Adjacent Trust Surfaces
-----------------------

|

*HyperShell*'s built-in TLS protects the **queue transport** and nothing else. A production
deployment touches at least two additional security boundaries that the *HyperShell*
process is not in a position to enforce: the **task database** and (when used) the
**SSH transport** for distributing clients or fetching task output. Both must be hardened
independently of the queue.

|

The Task Database
^^^^^^^^^^^^^^^^^

The database (SQLite or PostgreSQL) is the canonical source of truth for what tasks exist
and what their command strings are. The server reads pending tasks from the database and
hands them to clients for execution. **Anyone who can write rows into the ``task`` table
can execute arbitrary shell commands on every connected client** — equivalent to root
access on the entire compute fleet if clients run as root, or to user-level access to every
client host otherwise.

.. admonition:: Securing the database is the operator's responsibility
    :class: warning

    *HyperShell* does not authenticate or authorize callers at the database layer. It
    trusts the database connection. If you use PostgreSQL, the security of that PostgreSQL
    instance — network exposure, role/permission model, TLS configuration, backup access
    — is **part of your HyperShell threat surface** and must be treated with the same care
    as the queue itself. A SQL-injection bug in any unrelated application that shares the
    same database, or a leaked PostgreSQL password, is functionally equivalent to a stolen
    *HyperShell* authentication key.

**SQLite.** When ``database.provider = 'sqlite'`` (the default), the database is a local
file under the site library directory. Security reduces to filesystem permissions: the
file should be readable and writable only by the user that runs the *HyperShell* server.
Avoid placing the SQLite file on a network filesystem unless every host that mounts it is
inside the same trust boundary as the server itself.

**PostgreSQL.** When ``database.provider = 'postgres'``, the *HyperShell* server connects
via `psycopg (v3) <https://www.psycopg.org>`_ (the ``postgresql+psycopg`` dialect).
*HyperShell* constructs a standard SQLAlchemy URL and passes it to
:func:`sqlalchemy.create_engine`; everything related to transport security is configured
in that URL (or in ``connect_args``) and is delegated to ``psycopg`` and the underlying
``libpq``. *HyperShell* itself adds nothing.

For production deployments, prefer the ``postgres-system`` or ``postgres-c`` install extra
over ``postgres`` (see :ref:`install`): both link the operating-system ``libpq``/OpenSSL, so
the TLS stack receives OS security updates, whereas the default ``postgres`` extra bundles a
frozen copy inside the wheel.

Concretely, the database does **not** speak TLS unless your URL says so. A bare
``postgresql://user:pass@host/db`` connects in cleartext and accepts the server's
certificate (or lack thereof) without verification. To require TLS and verify the server,
append the standard ``libpq`` query parameters:

.. code-block:: toml

    [database]
    provider      = "postgres"
    database      = "hypershell"
    host          = "db.example.com"
    user          = "hypershell"
    password_eval = "cat /etc/hypershell/pg-pass.key"
    sslmode       = "verify-full"
    sslrootcert   = "/etc/hypershell/pg-ca.crt"


``sslmode`` accepts (in order of strength) ``disable``, ``allow``, ``prefer``, ``require``,
``verify-ca``, and ``verify-full``. Anything below ``verify-full`` is vulnerable to
man-in-the-middle attack against the database connection. The standard ``libpq``
documentation covers the full parameter set:
https://www.postgresql.org/docs/current/libpq-ssl.html.

In addition to transport security, harden the PostgreSQL instance itself:

* Bind PostgreSQL to a non-public interface and restrict access in ``pg_hba.conf`` to the
  hosts that actually run the *HyperShell* server.
* Create a dedicated PostgreSQL role for *HyperShell* with the minimum privileges needed
  to operate on the *HyperShell* schema. Do not reuse the ``postgres`` superuser.
* Rotate the database password on the same cadence as the *HyperShell* authentication
  key.
* Treat database backups with the same sensitivity as the live database — they contain
  the same command strings.

|

SSH for Cluster Distribution and Output Retrieval
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Two *HyperShell* features rely on SSH:

* :class:`~hypershell.cluster.ssh.SSHCluster` distributes client processes to remote hosts
  by invoking the system ``ssh`` binary (one ``subprocess`` per host); the host list, key
  material, and remote shell are configured through the user's standard ``~/.ssh/config``.
* ``hs info <task> --stdout`` / ``--stderr`` fetches the captured task output from the
  client host over SFTP — via ``paramiko`` (:class:`~hypershell.core.remote.SSHConnection`) —
  since output is *not* sent through the queue, when the task records a file that is not
  reachable from the reader's host. The file is streamed to the reader; no copy is kept.

.. versionchanged:: 2.10.0
   :pr:`131`: output fetched over SFTP is streamed, not copied into the reader's site. Output stored at an
   ``s3://`` destination is read from the store, not over SSH: access to it is governed by the
   store's credentials, which come from the standard AWS configuration (environment variables,
   profiles, the shared configuration and credentials files) and are never kept in *HyperShell*'s
   own configuration. Grant clients ``s3:PutObject`` and ``s3:GetObject`` on the destination,
   and readers ``s3:GetObject``; the bucket's own policy governs who else can read the output.
   Clients need read access as well as write: before removing a spool file under
   ``task.spool_keep``, a client confirms that its stored copy exists, a ``HeadObject`` request
   that S3 allows only with ``s3:GetObject``. A client with write access alone keeps every spool
   file and logs a warning for each.

   A launched *client* (``hs cluster`` in every launch mode, and a relay's site *clients*) is
   given its output destination on its command line, as ``--capture -o DEST``, so a process
   listing on its host shows it. A destination is a location (a directory or an ``s3://``
   prefix), not a credential: never put a key or secret in it. The store's credentials stay in
   the AWS configuration, as above.

Security for these paths is provided entirely by SSH itself — host key verification, key
rotation, ``authorized_keys`` policy, ``StrictHostKeyChecking``, and so on. *HyperShell*
does not bypass or weaken any of these controls. Treat the SSH configuration that
*HyperShell* uses with the same care you would treat any other SSH-based automation:
prefer key-based authentication, disable password auth, keep ``known_hosts`` populated,
and audit ``authorized_keys`` for unexpected entries.

-------------------

.. _security_relays:

Relays
------

|

.. versionadded:: 2.9.0
   :pr:`82`

A relay (``hs relay``, see :ref:`cli_relay`) joins a site to an upstream *server* across a wide-area
network. It is a *client* upstream and a *server* at its site, so it stands between two
authentication domains, and each keeps its own key.

* **Upstream.** The relay authenticates to the upstream *server* with the upstream key, read from
  ``[relay.upstream]`` (``auth``, or its ``auth_env`` and ``auth_eval`` forms), never from
  ``[server]`` and never from the relay's command line, which has no key option. The
  connection uses TLS, configured by ``[relay.upstream.tls]`` alone, so the site keeps the relay's
  own ``[server.tls]``. Across a wide-area hop, verify the upstream *server*: give
  ``relay.upstream.tls.cafile`` (a certificate authority, or the upstream *server*'s own
  certificate) or pin its ``relay.upstream.tls.fingerprint``. ``--no-tls`` turns TLS off on this
  hop only, with a warning; do not use it outside a trusted network.

* **At the site.** The relay-local *server* mints a fresh key for each run, as an autoscaling
  ``hs cluster`` does, and hands it to each site *client* in its environment
  (``HYPERSHELL_SERVER_AUTH``), never on its command line, as described under
  *How cluster launches hand the key to their clients* above. The launcher must pass the
  environment through. A site *client* passes that key to none of its tasks.

* **The upstream key stays in the relay process.** Site *clients* inherit the relay's environment,
  and tasks their *client*'s, so before the first site *client* starts the relay removes from its own
  environment every relay setting (``HYPERSHELL_RELAY_*``, and any other name the configuration
  reads as a relay setting) and every variable whose name or value holds the upstream key. When ``HYPERSHELL_CONFIG_FILE`` names a file with relay settings or the key
  in it, the site is given a copy without them (readable by its owner only, beside the relay
  database, and removed when the relay ends; a relay ended by SIGKILL, or by a second SIGTERM while
  it ends, leaves it behind, and the next relay on that database writes over it). The relay refuses
  to start if a site *client*'s command line (launcher, launcher arguments or template), or a
  variable exported to tasks (``[export]``), would carry the upstream key. This holds for every zone
  a relay serves: each zone's *clients* are launched the same way.

* **What the fence cannot cover.** It governs what the relay hands on: command lines and
  environments. A site *client* on a host that reads the same user or system configuration file as
  the relay reads whatever ``[relay.upstream]`` holds there. Keep a literal upstream key out of a
  shared configuration file: use ``auth_env`` or ``auth_eval``, or give the relay a configuration
  file of its own through ``HYPERSHELL_CONFIG_FILE``.

* **The roster.** A relay lists its site *clients* upstream by id and host only. Upstream they are
  attributed to the relay's site and the relay; a roster never claims a *client* of another relay.

A relay keeps its own SQLite database (see :ref:`database`); it holds the tasks the relay received
and their results until they are handed back, so protect it as you would the task database.

|

-------------------

Deployment Guides
-----------------

|

Local Single-Host (Default)
^^^^^^^^^^^^^^^^^^^^^^^^^^^

For ``LocalCluster`` and SSH-distributed workflows on a shared filesystem (the typical
HPC scenario), no operator action is required. The default configuration:

* Generates a self-signed certificate on first server start
* Writes it to the site library directory readable by every process on the host
* Configures the client to trust the same file (``cafile = '<auto>'`` mirrors ``cert``)
* Generates a fresh random authentication key per cluster invocation

The most common command therefore needs no security flags:

.. code-block:: shell

    seq 1000 | hsx -t 'echo {}' -N16

Cross-host workflows over SSH (``hsx --ssh 'a[00-32].cluster'``) inherit the same setup
provided that every host shares the site library directory via NFS, Lustre, GPFS, or
similar. The server writes the certificate once; every SSH-launched client reads it from
the same path.

.. admonition:: When the shared filesystem assumption breaks
    :class: note

    Each client resolves its TLS trust from its *own* configuration and environment — the
    launchers do not ship certificate material to clients. On a shared filesystem this
    resolves to the same server-generated certificate automatically; without one, give each
    client the server's trust anchor out of band. The simplest option is to pin the server
    fingerprint (``HYPERSHELL_SERVER_TLS_FINGERPRINT=SHA256:...``, logged by the server at
    ``INFO`` on first start); alternatively distribute the certificate to each node and set
    ``HYPERSHELL_SERVER_TLS_CAFILE`` (with ``HYPERSHELL_SERVER_TLS_SERVERNAME``). Never
    distribute the private key.

|

Linux Cluster Exposed to the Internet
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

For deployments that accept client connections from outside a trusted network — for
example, a head-node *HyperShell* server reachable over the public internet by remote
workers — the recommended configuration uses operator-managed certificates and a strong,
operator-managed authentication key.

**Step 1 — Generate a strong authentication key.**

.. code-block:: shell

    openssl rand -base64 48 > /etc/hypershell/auth.key
    chmod 600 /etc/hypershell/auth.key
    chown hypershell:hypershell /etc/hypershell/auth.key

Distribute this file securely to every client (e.g., via configuration management, a
secrets store, or out-of-band channel). Never check it into source control.

**Step 2 — Provision a real TLS certificate.**

The cleanest path for a server with a stable hostname is `Let's Encrypt
<https://letsencrypt.org/>`_ via ``certbot``:

.. code-block:: shell

    certbot certonly --standalone -d hypershell.example.com

This produces ``/etc/letsencrypt/live/hypershell.example.com/fullchain.pem`` (cert) and
``privkey.pem`` (key). Configure *HyperShell* to use them:

.. code-block:: toml

    # /etc/hypershell.toml
    [server]
    bind     = "0.0.0.0"
    auth_eval = "cat /etc/hypershell/auth.key"

    [server.tls]
    enabled     = true
    cert        = "/etc/letsencrypt/live/hypershell.example.com/fullchain.pem"
    key         = "/etc/letsencrypt/live/hypershell.example.com/privkey.pem"
    min_version = "TLSv1.3"

.. admonition:: ``_eval`` and ``_env`` suffixes
    :class: note

    Any setting with an ``_eval`` suffix is resolved by shelling out to the named command
    and capturing ``stdout``; ``_env`` reads the named environment variable. These are
    *cmdkit* features available on every configuration key. They let secrets stay outside
    the TOML file. For example, ``auth_eval = "vault read -field=value secret/hypershell"``
    or ``auth_env = "HYPERSHELL_AUTH_VALUE"``.

For environments without internet-reachable HTTP for ACME validation, use an internal CA
(e.g., HashiCorp Vault PKI, smallstep, FreeIPA). Configure the same ``cert``/``key`` paths
to point at the issued material.

**Step 3 — Configure the client to verify the server.**

If clients can resolve and connect to a public hostname covered by the server's cert, leave
``cafile`` unset and let the platform's default CA store handle verification:

.. code-block:: toml

    # client-side config
    [server]
    host      = "hypershell.example.com"
    auth_eval = "cat /etc/hypershell/auth.key"

If you used an internal CA, distribute the CA's root certificate to each client and pin it
explicitly:

.. code-block:: toml

    [server.tls]
    enabled    = true
    cafile     = "/etc/hypershell/internal-ca.crt"
    servername = "hypershell.example.com"   # require SAN match
    min_version = "TLSv1.3"

If you accept a self-signed certificate (acceptable for small operator-managed deployments),
pin the fingerprint instead — the server logs it at ``INFO`` on first start:

.. code-block:: toml

    [server.tls]
    enabled     = true
    fingerprint = "SHA256:AB:CD:EF:01:23:..."

**Step 4 — Restrict network exposure.**

Cryptography is not a substitute for network controls. Combine TLS with:

* A host firewall (``ufw``, ``firewalld``, ``iptables``) restricting the server port to
  known client IP ranges
* A perimeter firewall or VPN tunnel for cross-site connectivity
* `fail2ban <https://www.fail2ban.org/>`_ or equivalent to throttle abusive connection
  attempts
* OS-level rate limits (``iptables -m connlimit``) to bound the connection rate

**Step 5 — Run with least privilege.**

.. code-block:: shell

    useradd --system --shell /usr/sbin/nologin hypershell
    chown -R hypershell:hypershell /var/lib/hypershell /etc/hypershell
    # systemd unit running as User=hypershell, Group=hypershell

Never run the *HyperShell* server as ``root``. Tasks executed by clients run as whichever
user the client process runs as; constrain that user to the minimum privileges required
for the workload.

|

Kubernetes Deployment
^^^^^^^^^^^^^^^^^^^^^

Kubernetes is a natural fit for *HyperShell*: the server runs as a long-lived workload
(``StatefulSet`` if backed by SQLite on a ``PersistentVolume``, ``Deployment`` if backed
by PostgreSQL), and clients run as elastically-scaled ``Deployment`` or ``Job`` workloads.

**Certificate management with cert-manager.**

Use `cert-manager <https://cert-manager.io/>`_ to provision and rotate the server
certificate. A ``Certificate`` resource against an internal ``Issuer`` (or ACME-backed
``ClusterIssuer``) produces a ``Secret`` containing ``tls.crt``, ``tls.key``, and
``ca.crt``:

.. code-block:: yaml

    apiVersion: cert-manager.io/v1
    kind: Certificate
    metadata:
      name: hypershell-server
      namespace: hypershell
    spec:
      secretName: hypershell-server-tls
      issuerRef:
        name: internal-ca
        kind: ClusterIssuer
      commonName: hypershell-server.hypershell.svc.cluster.local
      dnsNames:
        - hypershell-server
        - hypershell-server.hypershell
        - hypershell-server.hypershell.svc.cluster.local
      duration: 2160h    # 90 days
      renewBefore: 360h  # 15 days

**Secret for the authentication key.**

Store the shared auth key as a ``Secret`` rather than embedding it in a manifest:

.. code-block:: shell

    kubectl create secret generic hypershell-auth \
        --namespace hypershell \
        --from-literal=auth="$(openssl rand -base64 48)"

**Server StatefulSet.**

Mount both Secrets into the server pod and expose the TLS configuration via environment
variables:

.. code-block:: yaml

    apiVersion: apps/v1
    kind: StatefulSet
    metadata:
      name: hypershell-server
      namespace: hypershell
    spec:
      serviceName: hypershell-server
      replicas: 1
      selector:
        matchLabels: { app: hypershell-server }
      template:
        metadata:
          labels: { app: hypershell-server }
        spec:
          containers:
            - name: server
              image: hypershell/hypershell:latest
              args: ["hs", "server", "--bind", "0.0.0.0"]
              env:
                - name: HYPERSHELL_SERVER_TLS_ENABLED
                  value: "true"
                - name: HYPERSHELL_SERVER_TLS_CERT
                  value: /tls/tls.crt
                - name: HYPERSHELL_SERVER_TLS_KEY
                  value: /tls/tls.key
                - name: HYPERSHELL_SERVER_TLS_MIN_VERSION
                  value: TLSv1.3
                - name: HYPERSHELL_SERVER_AUTH
                  valueFrom:
                    secretKeyRef: { name: hypershell-auth, key: auth }
              ports:
                - containerPort: 50001
                  name: queue
              volumeMounts:
                - { name: tls, mountPath: /tls, readOnly: true }
                - { name: data, mountPath: /var/lib/hypershell }
          volumes:
            - name: tls
              secret: { secretName: hypershell-server-tls }
      volumeClaimTemplates:
        - metadata: { name: data }
          spec:
            accessModes: [ReadWriteOnce]
            resources: { requests: { storage: 10Gi } }

**Service and NetworkPolicy.**

Expose the server as a ``ClusterIP`` Service and lock down access with a
``NetworkPolicy``:

.. code-block:: yaml

    apiVersion: v1
    kind: Service
    metadata:
      name: hypershell-server
      namespace: hypershell
    spec:
      selector: { app: hypershell-server }
      ports:
        - port: 50001
          targetPort: 50001
          name: queue
    ---
    apiVersion: networking.k8s.io/v1
    kind: NetworkPolicy
    metadata:
      name: hypershell-server-allow-clients
      namespace: hypershell
    spec:
      podSelector:
        matchLabels: { app: hypershell-server }
      policyTypes: [Ingress]
      ingress:
        - from:
            - podSelector:
                matchLabels: { app: hypershell-client }
          ports:
            - { protocol: TCP, port: 50001 }

**Client Deployment.**

Mount the same auth ``Secret`` and the CA from the cert-manager-issued ``Secret``:

.. code-block:: yaml

    apiVersion: apps/v1
    kind: Deployment
    metadata:
      name: hypershell-client
      namespace: hypershell
    spec:
      replicas: 8
      selector:
        matchLabels: { app: hypershell-client }
      template:
        metadata:
          labels: { app: hypershell-client }
        spec:
          containers:
            - name: client
              image: hypershell/hypershell:latest
              args:
                - "hs"
                - "client"
                - "--host"
                - "hypershell-server.hypershell.svc.cluster.local"
              env:
                - name: HYPERSHELL_SERVER_TLS_ENABLED
                  value: "true"
                - name: HYPERSHELL_SERVER_TLS_CAFILE
                  value: /tls/ca.crt
                - name: HYPERSHELL_SERVER_TLS_SERVERNAME
                  value: hypershell-server.hypershell.svc.cluster.local
                - name: HYPERSHELL_SERVER_AUTH
                  valueFrom:
                    secretKeyRef: { name: hypershell-auth, key: auth }
              volumeMounts:
                - { name: tls, mountPath: /tls, readOnly: true }
          volumes:
            - name: tls
              secret: { secretName: hypershell-server-tls }

The client's ``HYPERSHELL_SERVER_TLS_SERVERNAME`` matches the cert's SAN, which makes the
TLS layer reject any pod that happens to attach to the same Service but presents a
different certificate.

.. admonition:: Service mesh as an alternative
    :class: note

    If your cluster already runs a service mesh (Istio, Linkerd) with mTLS for all
    in-cluster traffic, you can rely on the mesh for transport security and disable
    *HyperShell*'s own TLS layer (set ``HYPERSHELL_SERVER_TLS_ENABLED=false``). The shared
    authentication key still gates queue access. This is appropriate when the mesh-provided
    identity model is authoritative and you want to avoid double encryption.

|

External Tunneling (Legacy)
^^^^^^^^^^^^^^^^^^^^^^^^^^^

For sites that pre-date built-in TLS or that already operate a sidecar tunneling layer for
other reasons, *HyperShell* can run over an external tunnel with its own TLS disabled.
This is documented for completeness; new deployments should prefer the built-in transport.

**VPN.** `WireGuard <https://www.wireguard.com/>`_,
`Tailscale <https://tailscale.com/>`_, or
`OpenVPN <https://openvpn.net/>`_ provide a transparent encrypted tunnel between client
and server hosts. *HyperShell* runs as if on a private network; no TLS configuration is
required on the *HyperShell* side, though enabling it adds defense-in-depth at negligible
cost.

**stunnel.** A ``stunnel`` sidecar can wrap a cleartext *HyperShell* connection in TLS:

.. code-block:: ini

    # server-side stunnel.conf
    [hypershell]
    accept  = 0.0.0.0:50001
    connect = 127.0.0.1:50000
    cert    = /path/to/server-cert.pem
    key     = /path/to/server-key.pem

    # client-side stunnel.conf
    [hypershell]
    client  = yes
    accept  = 127.0.0.1:50000
    connect = server.example.com:50001
    CAfile  = /path/to/ca-cert.pem
    verify  = 2

With this layout the *HyperShell* server binds ``localhost:50000`` and ``stunnel`` handles
TLS on port ``50001``. Disable *HyperShell*'s built-in TLS
(``HYPERSHELL_SERVER_TLS_ENABLED=false``) to avoid double-wrapping.

-------------------

Operational Recommendations
---------------------------

|

Independent of the deployment style above:

* **Rotate keys and certificates regularly.** A 90-day rotation cadence is a sensible
  default for both the auth key and the TLS certificate. cert-manager and Let's Encrypt
  handle the certificate side automatically; the auth key requires an operator-driven
  rolling restart of server and clients.

* **Run as an unprivileged user.** The *HyperShell* server itself does not require
  elevated privileges. Tasks run as the user that owns the client process; constrain that
  user accordingly.

* **Enable audit logging.** Set ``logging.style = "detailed"`` (or ``"system"``) and ship
  logs to a central collector. The server logs every client connection, every task
  dispatched, and every completion. See :ref:`logging <logging>` for details. The
  per-invocation auth key never appears in launch logs, but avoid shipping full configuration
  dumps (which contain a directly-set ``server.auth``) to shared log infrastructure.

* **Sanitize task input.** When generating tasks programmatically, treat the command
  string as a shell-injection vector — escape or template carefully, and never interpolate
  untrusted input into the command. ``hsx`` accepts arbitrary input from ``stdin`` by
  design; the trust boundary is whoever can write to that pipe.

* **Monitor connection patterns.** *HyperShell* does not itself log failed authentication or
  failed TLS handshakes — they are handled by the underlying multiprocessing / TLS layer and
  not surfaced in the application log, except that a connection closed at the TLS handshake
  deadline (``server.tls.handshake``) is logged — so watch for probes and connection surges at the
  network layer (firewall counters, ``fail2ban``, flow logs) rather than expecting them in
  *HyperShell*'s output.

-------------------

References
----------

|

* `Python multiprocessing.managers <https://docs.python.org/3/library/multiprocessing.html#managers>`_
* `Python ssl module <https://docs.python.org/3/library/ssl.html>`_
* `cryptography library <https://cryptography.io/>`_
* `cert-manager <https://cert-manager.io/>`_
* `Let's Encrypt <https://letsencrypt.org/>`_
* `WireGuard <https://www.wireguard.com/>`_
* `Tailscale <https://tailscale.com/>`_
* `stunnel <https://www.stunnel.org/>`_

-------------------

Summary
-------

|

*HyperShell* enables powerful parallel computing but requires careful attention to security
because it executes arbitrary shell commands by design. The two essential controls
*HyperShell* itself provides are the shared **authentication key** that gates the queue
and the **TLS layer** that protects queue traffic on the wire. Both are enabled by default
and self-provisioning on a single host; both are configurable end-to-end for multi-host
deployments through TOML, environment variables, and CLI flags. Beyond the
queue, the **task database** (especially PostgreSQL) and any **SSH transports** used for
client distribution or output retrieval are adjacent trust surfaces that must be hardened
independently.

Recommended practice:

1. **Local single-host workflows** — accept the defaults. Auto-generated self-signed
   certificates and per-invocation auth keys are sufficient.
2. **Multi-host on trusted networks** — accept the defaults if the site library directory
   is shared; otherwise pin the server fingerprint on each client.
3. **Multi-host across untrusted networks** — provision a real certificate (Let's Encrypt
   or an internal CA), distribute a strong shared auth key out of band, restrict the
   server port at the firewall, run as an unprivileged user, and require
   ``sslmode=verify-full`` for any PostgreSQL connection.
4. **Kubernetes** — use cert-manager for certificates, ``Secret`` for the auth key,
   ``NetworkPolicy`` for connectivity, and consider an existing service mesh as an
   alternative transport-security layer.
5. **Database and SSH** — treat the PostgreSQL instance and your SSH key/host-key policy
   as part of the *HyperShell* threat surface. A leaked database password or a permissive
   ``authorized_keys`` defeats every protection in the queue.

For questions or to report security vulnerabilities, please contact the maintainers via
the `GitHub repository <https://github.com/hypershell/hypershell>`_ or join the
`Discord <https://discord.gg/wmv5gyUfkN>`_ community.
