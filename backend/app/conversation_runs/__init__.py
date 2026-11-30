"""How a conversation's work is carried out: its inbox, the worker and the outbox.

* ``site`` decides where accepted work executes (this process or a run worker), per job
  type.
* ``jobs`` is the ``conversation.run`` job: one chat run is one job, held by a worker's
  lease.
* ``triggers`` is the ``trigger.run`` job: one trigger firing, executed at most once.
* ``commands`` stores what an edit, a regeneration or an interrupt answer needs (sealed,
  with the run) so that a worker can start it.
* ``committed`` follows a run's stored events from a process that does not execute it.
* ``lifecycle`` waits for a run to end (``wait_run``).
* ``status`` answers what a conversation is doing right now.

An Agent API call, blocking or streaming, is the ``agent_api.run`` job
(``app.agent_api.run_jobs``).

The API accepts input and delivers results; execution belongs to the worker. Until a path
is moved, it keeps executing where it was accepted and says so (``site``). Readers of a
run that executes elsewhere are woken by its commits (``app.jobs.wake``) and always read
the database for the answer.
"""
