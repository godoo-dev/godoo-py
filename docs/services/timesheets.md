# Timesheets Service

Access via `client.timesheets`.  Tracks time on projects via `account.analytic.line`.

## Timer workflow

<!-- atlas: modules/timesheets-zero-hour-line -->

Odoo 18 Community has no timesheet timer: `hr_timesheet` adds no timer flag and
no `timer_start` field. The service emulates one with ordinary lines. A line
with zero hours counts as running, and `stop_timer` computes the elapsed time
from the line's `create_date`. Odoo Enterprise has its own timer, which this
service does not use.

```python
from godoo.client.services.timesheets.types import TimerStartOptions

# Start a timer on a project
entry = await client.timesheets.start_timer(
    TimerStartOptions(project_id=3, task_id=12, description="Bug fix #451")
)
timesheet_id = entry["id"]

# ... do work ...

# Stop the timer -- hours are computed from elapsed time
result = await client.timesheets.stop_timer(timesheet_id)
print(f"Logged {result['unit_amount']:.2f} hours")
```

## Manual logging

For time already completed, use `log_time` with explicit hours:

```python
from godoo.client.services.timesheets.types import LogTimeOptions

entry = await client.timesheets.log_time(
    LogTimeOptions(
        project_id=3,
        task_id=12,
        hours=2.5,
        description="Code review",
        date="2026-03-24",
    )
)
```

## Methods

### start_timer

Create a timesheet entry dated today (UTC) with `unit_amount=0`. Returns the
created record dict. Nothing else marks the entry as a timer.

### stop_timer

Compute the hours elapsed since the entry's `create_date`, rounded to two
decimals with a minimum of 0.01, and write them to `unit_amount`. Returns the
updated record dict. It does not check that the entry has zero hours, so calling
it on a completed entry overwrites the logged hours.

### get_running_timers

List the employee's entries with `unit_amount` 0, newest first. This includes
any zero-hour line with that employee, whether or not `start_timer` created it:

```python
timers = await client.timesheets.get_running_timers()
for t in timers:
    print(t["id"], t["name"], t["project_id"])
```

### log_time

Create a completed timesheet entry with explicit hours.  Returns the created
record dict.

### list_timesheets

List timesheet entries with optional filters:

```python
from godoo.client.services.timesheets.types import TimesheetListOptions

entries = await client.timesheets.list_timesheets(
    TimesheetListOptions(project_id=3, limit=20, order="date desc")
)
```

## Employee resolution

<!-- atlas: modules/timesheets-employee-auto-resolved-from-user -->

Odoo can use the current company to choose a default employee when creating
a timesheet. The Python service resolves the employee itself. If you omit
`employee_id`, `start_timer`, `get_running_timers` and `log_time` use the
attendance service’s lookup by user. Pass an explicit ID if your user has
several employee records.
