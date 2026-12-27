"""The numbers behind the Stats page: every finished print with its time, filament, electricity and cost.

The page adds these up itself, because only the browser knows where the owner's days begin.
"""

from datetime import datetime, timezone

from flask import jsonify, request, send_from_directory

from print_history import OPEN_STATES, epoch


def start_time(value):
    """'since' from the page as UTC text that compares with stored times, or '' for all time."""
    if not value:
        return ''
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            raise ValueError
        return moment.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        raise ValueError('Choose a valid start date.') from None


def register_stats(app, db):
    @app.get('/stats')
    def stats_page():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/stats')
    def stats():
        since = start_time(request.args.get('since', ''))
        # Prints still running have no result or filament yet.
        ended = f'j.state NOT IN ({",".join("?" * len(OPEN_STATES))}) AND j.ended_at IS NOT NULL AND j.started_at>=?'
        args = (*OPEN_STATES, since)
        with db() as c:
            jobs = c.execute(
                'SELECT j.id,j.name,j.printer_id,COALESCE(r.name,j.printer_name) AS printer,j.model_id,'
                'm.title AS model,pr.name AS project,j.state,j.started_at,j.ended_at,j.approx,j.error,j.notes,'
                'x.kwh,x.cost AS energy_cost,COALESCE(x.approx,0) AS energy_approx '
                'FROM print_jobs j LEFT JOIN printers r ON j.printer_id=r.id LEFT JOIN models m ON j.model_id=m.id '
                'LEFT JOIN plates pl ON j.plate_id=pl.id LEFT JOIN projects pr ON pl.project_id=pr.id '
                'LEFT JOIN print_energy x ON x.job_id=j.id '
                f'WHERE {ended} ORDER BY j.started_at,j.id',
                args,
            ).fetchall()
            used = {}
            for r in c.execute(
                'SELECT u.job_id,u.name,u.color,u.grams,u.cost,u.approx FROM filament_usage u '
                f"JOIN print_jobs j ON u.job_id=j.id WHERE u.source!='adjust' AND {ended} ORDER BY u.grams DESC,u.id",
                args,
            ):
                row = dict(r)
                row['approx'] = bool(row['approx'])
                used.setdefault(row.pop('job_id'), []).append(row)
            recorded = bool(jobs) or c.execute('SELECT 1 FROM print_jobs LIMIT 1').fetchone() is not None
            currency = app.extensions['filament'].settings(c)['currency']
        prints = []
        for row in jobs:
            job = dict(row)
            job['approx'], job['energy_approx'] = bool(job['approx']), bool(job['energy_approx'])
            job['minutes'] = max(0, round((epoch(job['ended_at']) - epoch(job['started_at'])) / 60))
            job['usage'] = used.get(job['id'], [])
            prints.append(job)
        problem = app.extensions['energy'].problem
        return jsonify(prints=prints, currency=currency, recorded=recorded, energy_problem=problem)
