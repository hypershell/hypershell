Get metadata and/or task outputs.

Query for the full metadata on task by ID.
Extract a specific field using ``-x``/``--extract``.

Alternatively, dump the captured standard output, errors or resource
metrics from the finished task (if captured). These are read from the
location the task records, byte for byte; a file on the client host
that cannot be found here is streamed from that host over SFTP.
