"""How a conversation's work is carried out: its inbox, the worker and the outbox.

* ``site`` decides where an accepted run executes (this process or a job worker).
* ``jobs`` is the ``conversation.run`` job: one run is one job, held by a worker's lease.
* ``status`` answers what a conversation is doing right now.

The API accepts input and delivers results; execution belongs to the worker. Until a path
is moved, it keeps executing where it was accepted and says so (``site``).
"""
