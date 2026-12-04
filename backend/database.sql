/* Email Blaster license server: database schema.
   Import in phpMyAdmin (XAMPP): select the database, Import tab,
   choose this file. Or from the MySQL shell:
   mysql -u root < database.sql
*/
CREATE DATABASE IF NOT EXISTS Email_blaster_license
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE Email_blaster_license;

CREATE TABLE IF NOT EXISTS licenses (
    id INT AUTO_INCREMENT PRIMARY KEY,
    key_hash CHAR(64) NOT NULL UNIQUE,
    customer_email VARCHAR(190) NOT NULL,
    plan ENUM('monthly', '3months', '6months', 'yearly', 'lifetime') NOT NULL DEFAULT 'monthly',
    max_machines TINYINT UNSIGNED NOT NULL DEFAULT 1,
    expires_at DATETIME NULL,
    status ENUM('active', 'revoked') NOT NULL DEFAULT 'active',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_customer_email (customer_email)
) ENGINE=InnoDB;

/* Existing installs: add the 3 and 6 month plans to old tables.
   Safe to run on every import. */
ALTER TABLE licenses MODIFY plan
    ENUM('monthly', '3months', '6months', 'yearly', 'lifetime')
    NOT NULL DEFAULT 'monthly';

CREATE TABLE IF NOT EXISTS activations (
    id INT AUTO_INCREMENT PRIMARY KEY,
    license_id INT NOT NULL,
    hwid VARCHAR(128) NOT NULL,
    machine_name VARCHAR(190) NULL,
    last_seen_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uniq_license_hwid (license_id, hwid),
    FOREIGN KEY (license_id) REFERENCES licenses(id) ON DELETE CASCADE
) ENGINE=InnoDB;

/* Admin account for the panel. Created once, on first run, from the
   setup form. Only one admin exists; there is no registration page. */
CREATE TABLE IF NOT EXISTS admin_users (
    id INT AUTO_INCREMENT PRIMARY KEY,
    password_hash VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;
