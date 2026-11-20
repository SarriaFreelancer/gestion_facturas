import pymysql
from backend.config.settings import DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME

def run_migration():
    print("Iniciando migración v7: onlyRequiresSignature, expectedDayOfMonth, estimatedArrivalDate, invoice_alerts...")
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
            cur.execute(
                "SELECT COUNT(*) as cnt FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND COLUMN_NAME=%s",
                (DB_NAME, table, col)
            )
            row = cur.fetchone()
            if row['cnt'] == 0:
                cur.execute(f"ALTER TABLE `{table}` ADD COLUMN `{col}` {col_def}")
                print(f"Columna `{col}` agregada a `{table}`.")
            else:
                print(f"Columna `{col}` ya existe en `{table}`.")

        # 1. Columnas en invoices
        add_column_if_not_exists('invoices', 'onlyRequiresSignature', "TINYINT(1) NOT NULL DEFAULT 0")
        add_column_if_not_exists('invoices', 'expectedDayOfMonth', "INT NULL DEFAULT NULL")
        add_column_if_not_exists('invoices', 'estimatedArrivalDate', "VARCHAR(20) NULL DEFAULT NULL")
        add_column_if_not_exists('invoices', 'emailSent', "VARCHAR(10) NOT NULL DEFAULT 'NO'")
        add_column_if_not_exists('invoices', 'emailSentAt', "DATETIME NULL DEFAULT NULL")

        # 2. Columnas en facture_inbox_documents
        add_column_if_not_exists('facture_inbox_documents', 'onlyRequiresSignature', "TINYINT(1) NOT NULL DEFAULT 0")

        # 3. Columnas oficiales SAP en sap_presolicitudes (29 campos oficiales)
        sap_cols = [
            ("docType", "VARCHAR(50) DEFAULT 'PEDIDO'"),
            ("itemType", "VARCHAR(50) DEFAULT 'Servicios'"),
            ("itemDescription", "VARCHAR(255) NULL"),
            ("additionalDescription", "TEXT NULL"),
            ("requiredQuantity", "DECIMAL(15,4) DEFAULT 1.0"),
            ("unit", "VARCHAR(20) DEFAULT 'Und'"),
            ("infoPrice", "DECIMAL(15,2) DEFAULT 0.0"),
            ("taxIndicator", "VARCHAR(20) DEFAULT 'IVAD33'"),
            ("taxPercentage", "DECIMAL(5,2) DEFAULT 19.0"),
            ("discountPercentage", "DECIMAL(5,2) DEFAULT 0.0"),
            ("warehouse", "VARCHAR(50) DEFAULT 'Servic01'"),
            ("totalMl", "DECIMAL(15,2) DEFAULT 0.0"),
            ("motive", "VARCHAR(255) NULL"),
            ("originCountry", "VARCHAR(10) DEFAULT 'CO'"),
            ("foreignUnitPrice", "DECIMAL(15,2) DEFAULT 0.0"),
            ("transportRequestDate", "VARCHAR(30) NULL"),
            ("billingManagement", "VARCHAR(10) DEFAULT 'SI'"),
            ("donationNovelty", "VARCHAR(255) NULL"),
            ("freeText", "TEXT NULL"),
            ("currency", "VARCHAR(10) DEFAULT 'COP'"),
            ("donationNovelty2", "VARCHAR(255) NULL"),
            ("giftNovelty", "VARCHAR(255) NULL"),
            ("status", "VARCHAR(50) DEFAULT 'Borrador'")
        ]
        for col_name, col_def in sap_cols:
            add_column_if_not_exists('sap_presolicitudes', col_name, col_def)

        # 4. Tabla invoice_alerts para seguimiento, predicción y notificaciones por correo
        cur.execute("""
            CREATE TABLE IF NOT EXISTS invoice_alerts (
                id VARCHAR(64) PRIMARY KEY,
                supplierId VARCHAR(64) NULL,
                supplierName VARCHAR(255) NOT NULL,
                conceptName VARCHAR(255) NOT NULL,
                area VARCHAR(100) NOT NULL,
                alertType VARCHAR(50) NOT NULL,
                estimatedDate VARCHAR(20) NOT NULL,
                monthPeriod VARCHAR(20) NOT NULL,
                invoiceNumber VARCHAR(100) NULL,
                amount DECIMAL(15,2) DEFAULT 0.00,
                contactEmail VARCHAR(255) NULL,
                emailSent TINYINT(1) DEFAULT 0,
                emailSentAt DATETIME NULL,
                status VARCHAR(50) DEFAULT 'PENDIENTE',
                message TEXT NULL,
                createdAt DATETIME DEFAULT CURRENT_TIMESTAMP,
                updatedAt DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                INDEX idx_period (monthPeriod, supplierName(50)),
                INDEX idx_alert_type (alertType, status)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
        """)
        print("Tabla `invoice_alerts` verificada/creada exitosamente.")

        print("Migración v7 completada con éxito.")
    except Exception as e:
        print(f"Error en migración v7: {e}")
        raise e
    finally:
        cur.close()
        conn.close()

if __name__ == "__main__":
    run_migration()
