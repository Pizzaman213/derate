import { DatabaseSync } from 'node:sqlite';
import { randomUUID } from 'node:crypto';
import { mkdirSync, chmodSync } from 'node:fs';
import { join } from 'node:path';

export class LocalDatabase {
  readonly db: DatabaseSync;
  readonly ownerId: string;
  readonly directory: string;
  private transactionDepth = 0;
  constructor(directory = '/data') {
    this.directory = directory;
    mkdirSync(directory, { recursive: true, mode: 0o700 });
    const filename = join(directory, 'cadam.sqlite');
    this.db = new DatabaseSync(filename);
    chmodSync(filename, 0o600);
    this.db.exec('PRAGMA foreign_keys = ON; PRAGMA journal_mode = WAL; PRAGMA busy_timeout = 5000;');
    const check = this.db.prepare('PRAGMA quick_check').get();
    if (check?.quick_check !== 'ok') throw new Error('CADAM database integrity check failed');
    this.db.exec(`CREATE TABLE IF NOT EXISTS local_owner (
      singleton INTEGER PRIMARY KEY CHECK (singleton = 1), id TEXT NOT NULL UNIQUE
    )`);
    this.db.prepare('INSERT OR IGNORE INTO local_owner(singleton, id) VALUES (1, ?)').run(randomUUID());
    this.ownerId = String(this.db.prepare('SELECT id FROM local_owner WHERE singleton = 1').get()!.id);
  }
  transaction<T>(operation: () => T): T {
    const nested = this.transactionDepth > 0;
    const savepoint = `cadam_nested_${this.transactionDepth}`;
    this.db.exec(nested ? `SAVEPOINT ${savepoint}` : 'BEGIN IMMEDIATE');
    this.transactionDepth++;
    try {
      const result = operation();
      this.db.exec(nested ? `RELEASE SAVEPOINT ${savepoint}` : 'COMMIT');
      return result;
    } catch (error) {
      if (nested) {
        this.db.exec(`ROLLBACK TO SAVEPOINT ${savepoint}`);
        this.db.exec(`RELEASE SAVEPOINT ${savepoint}`);
      } else {
        this.db.exec('ROLLBACK');
      }
      throw error;
    } finally {
      this.transactionDepth--;
    }
  }
  close() { this.db.close(); }
}

let current: LocalDatabase | undefined;
export function localDatabase(): LocalDatabase {
  return current ??= new LocalDatabase();
}
