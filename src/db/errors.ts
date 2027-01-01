/**
 * Database and repository error classes.
 */

export class DatabaseError extends Error {
  constructor(message: string, public readonly cause?: unknown) {
    super(message);
    this.name = "DatabaseError";
  }
}

export class NotFoundError extends DatabaseError {
  constructor(entity: string, identifier: string | number) {
    super(`${entity} with identifier '${identifier}' not found`);
    this.name = "NotFoundError";
  }
}

export class UserNotFoundError extends NotFoundError {
  constructor(identifier: string | number) {
    super("User", identifier);
    this.name = "UserNotFoundError";
  }
}

export class GroupNotFoundError extends NotFoundError {
  constructor(identifier: string | number) {
    super("Group", identifier);
    this.name = "GroupNotFoundError";
  }
}

export class MemoryNotFoundError extends NotFoundError {
  constructor(id: number) {
    super("Memory", id);
    this.name = "MemoryNotFoundError";
  }
}

export class ConstraintViolationError extends DatabaseError {
  constructor(message: string, cause?: unknown) {
    super(message, cause);
    this.name = "ConstraintViolationError";
  }
}
