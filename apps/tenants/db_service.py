import pyodbc
from django.conf import settings


def _build_conn_str(database='master'):
    db_cfg = settings.DATABASES['default']
    host = db_cfg.get('HOST', 'localhost')
    user = db_cfg.get('USER', '')
    password = db_cfg.get('PASSWORD', '')
    options = db_cfg.get('OPTIONS', {})
    driver = options.get('driver', 'ODBC Driver 18 for SQL Server')
    extra = options.get('extra_params', '')

    conn_str = (
        f'DRIVER={{{driver}}};'
        f'SERVER={host};'
        f'DATABASE={database};'
        f'UID={user};'
        f'PWD={password};'
    )
    if extra:
        conn_str += extra + ';'
    return conn_str


def list_databases():
    """Return list of user database names (excludes system DBs) on the SQL Server instance."""
    conn_str = _build_conn_str('master')
    with pyodbc.connect(conn_str, timeout=10) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT name FROM sys.databases "
            "WHERE database_id > 4 AND state_desc = 'ONLINE' "
            "ORDER BY name"
        )
        return [row.name for row in cursor.fetchall()]


def get_staff_emails(database_name, domains):
    """
    Query STAFFEMAIL + STAFF in the given database using cross-DB reference,
    filtered to the supplied domains list.
    Returns list of (staff_name, email_address) tuples.
    """
    if not domains or not database_name:
        return []

    domain_conditions = ' OR '.join(
        f"se.EmailAddress LIKE '%@{d}'" for d in domains
    )

    # Cross-database query using fully-qualified table names
    sql = f"""
        SELECT S.StaffName, T0.EmailAddress
        FROM (
            SELECT se.StaffIdent,
                   ROW_NUMBER() OVER(PARTITION BY se.StaffIdent ORDER BY se.LastUpdatedDateTime DESC) AS rnk,
                   se.EmailAddress
            FROM [{database_name}].[dbo].[STAFFEMAIL] se
            WHERE se.Status = 'F'
              AND se.FirmEmailTypeLabelName = 'System Email'
              AND ({domain_conditions})
        ) T0
        LEFT JOIN [{database_name}].[dbo].[STAFF] S ON S.StaffIdent = T0.StaffIdent
        WHERE T0.rnk = 1
        ORDER BY S.StaffName
    """

    pbi_db = settings.DATABASES['default'].get('NAME', 'pbi_portal')
    conn_str = _build_conn_str(pbi_db)
    with pyodbc.connect(conn_str, timeout=30) as conn:
        cursor = conn.cursor()
        cursor.execute(sql)
        return [(row.StaffName or '', row.EmailAddress or '') for row in cursor.fetchall()]
