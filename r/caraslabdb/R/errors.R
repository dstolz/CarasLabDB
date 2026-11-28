# Errors and warnings of the CarasLabDB R client.
#
# Every error this client raises by itself is a condition of class
# "CarasLabDBError" and of class "CarasLabDB_<identifier>", where the
# identifier is the name the MATLAB class uses for the same condition
# ("eventNotFound" for MATLAB's CarasLabDB:eventNotFound), so
#     tryCatch(db$get_event_detail(event_id = id),
#              CarasLabDB_eventNotFound = function(e) NULL)
# reads the same in every client. An error the *database* raises (a
# constraint, a trigger, a missing privilege) is not wrapped: it reaches the
# caller as the driver's error, with the database's own message.

caras_stop <- function(identifier, ...) {
  message <- paste0(...)
  stop(structure(
    class = c(paste0("CarasLabDB_", identifier), "CarasLabDBError", "error", "condition"),
    list(message = paste0("CarasLabDB:", identifier, ": ", message), call = NULL,
         identifier = identifier)))
}

caras_warn <- function(identifier, ...) {
  message <- paste0(...)
  warning(structure(
    class = c(paste0("CarasLabDB_", identifier), "CarasLabDBWarning", "warning", "condition"),
    list(message = paste0("CarasLabDB:", identifier, ": ", message), call = NULL,
         identifier = identifier)))
}

invalid <- function(...) caras_stop("invalidValue", ...)
