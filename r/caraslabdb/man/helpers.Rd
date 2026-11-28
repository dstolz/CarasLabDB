\name{caraslabdb-helpers}
\alias{caraslabdb-helpers}
\alias{json_text}
\alias{normalize_tag}
\alias{parse_tag}
\alias{display_tag}
\alias{normalize_variable_name}
\alias{record_event_columns}
\alias{file_checksum}
\title{Helpers that need no database}
\description{
The static helpers of the MATLAB class \code{CarasLabDB}, as functions.
}
\usage{
json_text(text)
normalize_tag(tags, allow_wildcard = FALSE)
parse_tag(tag, allow_wildcard = FALSE)
display_tag(tags)
normalize_variable_name(names)
record_event_columns(event_type)
file_checksum(file_path, algo = "sha256")
}
\arguments{
\item{text}{One string of JSON.}
\item{tags, tag}{Tags such as \code{"Stage:Raw"} or \code{"auditory_cortex"}
  (\code{tag}: exactly one).}
\item{allow_wildcard}{Also accept the value \code{*} ("any tag of the
  namespace"), which only tag filters understand.}
\item{names}{Variable names.}
\item{event_type}{\code{"analysis"}, \code{"recording"}, \code{"behavior"}
  or \code{"husbandry"}.}
\item{file_path}{A file.}
\item{algo}{\code{"sha256"} (the default) or \code{"md5"}.}
}
\details{
\code{json_text} marks JSON text to be sent to a jsonb column as written,
instead of being encoded from a list; the text must parse as JSON.

\code{normalize_tag} gives the canonical spelling of tags, like
\code{lab.fn_canonical_tag}: lower case, surrounding spaces removed, a tag
with no colon placed in the reserved \code{tag} namespace. \code{parse_tag}
splits one tag into its namespace and value; \code{display_tag} shows a bare
tag without its \code{tag:} prefix.

\code{normalize_variable_name} gives the canonical spelling of variable
names, like \code{lab.fn_canonical_variable}: lower case and single spaces.

\code{record_event_columns} lists the detail columns the method
\code{record_event} may write for an event type.

\code{file_checksum} gives the checksum of a file's contents as lower-case
hex, the form \code{lab.artifact.checksum} stores.

A value that cannot be normalised is an error of class
\code{CarasLabDB_invalidTag}, \code{CarasLabDB_invalidVariableName},
\code{CarasLabDB_invalidJson} or \code{CarasLabDB_invalidValue}.
}
\value{
\code{json_text}: the text, marked as JSON. \code{normalize_tag},
\code{display_tag}, \code{normalize_variable_name},
\code{record_event_columns}: character vectors. \code{parse_tag}: a list with
\code{namespace} and \code{value}. \code{file_checksum}: one string.
}
\examples{
normalize_tag(c(" Stage:Raw ", "Auditory_Cortex"))
parse_tag("stage:raw")
normalize_variable_name(" Probe   Depth ")
record_event_columns("behavior")
}
\seealso{\code{\link{CarasLabDB}}}
