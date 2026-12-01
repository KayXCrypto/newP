from sqlalchemy import create_engine

# PostgreSQL
engine = create_engine(
    "postgresql+psycopg2://itdmd:T_cTe09pVM^Ijyvw@10.69.20.68:5433/VNCCISQ1",
    pool_pre_ping=True,
    pool_size=20,
    max_overflow=40,
    pool_timeout=30,
    pool_recycle=1800
)

TABLE_ENGINES = {
    "itsec_camera_offline_record": engine
}
