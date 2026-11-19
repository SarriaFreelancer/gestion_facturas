import pymysql
from backend.config.settings import DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME

def run_migration():
    print("Iniciando migración v6: aiReadingStatus, aiShortSummary, dianEventsStatus, authorizedAreas...")
    conn = pymysql.connect(
        host=DB_HOST,
        user=DB_USER,
        password=DB_PASSWORD,
        port=DB_PORT,
        database=DB_NAME,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True
    )
    cur = conn.cursor()

    try:
        def add_column_if_not_exists(table, col, col_def):
            cur.execute("SELECT COUNT(*) as cnt FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND COLUMN_NAME=%s", (DB_NAME, table, col))
            row = cur.fetchone()
            if row['cnt'] == 0:
                cur.execute(f"ALTER TABLE `{table}` ADD COLUMN `{col}` {col_def}")
                print(f"Columna `{col}` agregada a `{table}`.")
            else:
                print(f"Columna `{col}` ya existe en `{table}`.")

        # 1. Tabla invoices
        add_column_if_not_exists('invoices', 'aiReadingStatus', "VARCHAR(50) DEFAULT 'PENDIENTE'")
        add_column_if_not_exists('invoices', 'aiShortSummary', "TEXT NULL")
        add_column_if_not_exists('invoices', 'dianEventsStatus', "VARCHAR(50) DEFAULT 'PENDIENTE'")
        add_column_if_not_exists('invoices', 'recurrentParentId', "VARCHAR(100) NULL")
        add_column_if_not_exists('invoices', 'recurrentMatchReason', "TEXT NULL")
        try:
            cur.execute("ALTER TABLE `invoices` MODIFY COLUMN `delivered` VARCHAR(20) NOT NULL DEFAULT 'NO'")
            cur.execute("ALTER TABLE `invoices` MODIFY COLUMN `deliveryDate` VARCHAR(50) NULL")
            cur.execute("""
                ALTER TABLE `invoices` 
                    MODIFY COLUMN `supplierId` VARCHAR(100) NULL,
                    MODIFY COLUMN `supplierName` VARCHAR(255) NULL,
                    MODIFY COLUMN `type` ENUM('QUOTATION','INVOICE') NULL DEFAULT 'INVOICE',
                    MODIFY COLUMN `description` TEXT NULL,
                    MODIFY COLUMN `invoiceCode` VARCHAR(100) NULL,
                    MODIFY COLUMN `remissionDate` DATETIME NULL,
                    MODIFY COLUMN `amount` DOUBLE NULL DEFAULT 0.0
            """)
        except Exception:
            pass

        # 2. Tabla facture_inbox_documents
        add_column_if_not_exists('facture_inbox_documents', 'aiReadingStatus', "VARCHAR(50) DEFAULT 'PENDIENTE'")
        add_column_if_not_exists('facture_inbox_documents', 'aiShortSummary', "TEXT NULL")
        add_column_if_not_exists('facture_inbox_documents', 'dianEventsStatus', "VARCHAR(50) DEFAULT 'PENDIENTE'")
        add_column_if_not_exists('facture_inbox_documents', 'subtotalAmount', "DECIMAL(15, 2) DEFAULT 0.00")
        add_column_if_not_exists('facture_inbox_documents', 'ivaAmount', "DECIMAL(15, 2) DEFAULT 0.00")
        add_column_if_not_exists('facture_inbox_documents', 'aiSummary', "TEXT NULL")
        add_column_if_not_exists('facture_inbox_documents', 'contractNumber', "VARCHAR(100) NULL")
        add_column_if_not_exists('facture_inbox_documents', 'referenceNumber', "VARCHAR(100) NULL")
        add_column_if_not_exists('facture_inbox_documents', 'consensusConfirmed', "TINYINT(1) DEFAULT 0")
        add_column_if_not_exists('facture_inbox_documents', 'verificationPasses', "INT DEFAULT 0")

        # 3. Tabla users
        add_column_if_not_exists('users', 'authorizedAreas', "TEXT NULL")

        print("Migración v6 ejecutada con éxito.")

    except Exception as e:
        print(f"Error durante la migración v6: {e}")
        raise e
    finally:
        cur.close()
        conn.close()

if __name__ == '__main__':
    run_migration()
