-- Tablas mínimas para las pruebas (base de datos de pruebas, no la real).
CREATE TABLE IF NOT EXISTS facture_inbox_documents (
  id VARCHAR(120) PRIMARY KEY, documentNumber VARCHAR(100), dianStatus VARCHAR(40),
  pdfDownloaded TINYINT DEFAULT 0, pdfPath TEXT, updatedAt DATETIME
);
DELETE FROM facture_inbox_documents;
INSERT INTO facture_inbox_documents VALUES
  ('facture-A1','A1',NULL,0,NULL,NOW()),
  ('facture-B2','B2','ACEPTADO',1,'x',NOW());
DROP TABLE IF EXISTS users;
CREATE TABLE users (
  id VARCHAR(64) PRIMARY KEY, username VARCHAR(100), name VARCHAR(100), email VARCHAR(150),
  password VARCHAR(255), role VARCHAR(40), area VARCHAR(100), supplierNit VARCHAR(40),
  supplierId VARCHAR(64), phone VARCHAR(40), status VARCHAR(20), authorizedAreas TEXT,
  createdAt DATETIME DEFAULT CURRENT_TIMESTAMP
);
