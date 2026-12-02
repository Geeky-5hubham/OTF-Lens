from fastapi import FastAPI


def register_routes(app: FastAPI) -> None:
    from otflens.api.routes import analysis, assistant, auth, connections, storage, tables, workspace

    for r in (auth.router, connections.router, tables.router, storage.router, analysis.router, analysis.global_router, workspace.router, assistant.router,
              assistant.admin_router):
        app.include_router(r)
