from backend.repositories.mysql_repository import MySQLRepository
from backend.utils.storage_hierarchy import ensure_area_supplier_hierarchy

def main():
    repo = MySQLRepository()
    with repo.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT area FROM suppliers WHERE area IS NOT NULL AND area != ''")
            areas = [r['area'] for r in cur.fetchall()]
            for a_name in areas:
                cur.execute("SELECT name FROM suppliers WHERE area = %s", (a_name,))
                sup_names = [r['name'] for r in cur.fetchall() if r.get('name')]
                ensure_area_supplier_hierarchy(a_name, suppliers=sup_names)
                print(f"Área '{a_name}': {len(sup_names)} proveedores estructurados.")

if __name__ == '__main__':
    main()
