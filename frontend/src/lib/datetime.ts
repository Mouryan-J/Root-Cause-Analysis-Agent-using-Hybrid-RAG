/**
 * A time as a `datetime-local` input value ("YYYY-MM-DDTHH:mm") in the
 * browser's local time. `toISOString()` alone gives UTC, which the input then
 * shows and submits as local time: off by the browser's UTC offset.
 */
export function localDateTimeValue(date: Date = new Date()): string {
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
  return local.toISOString().slice(0, 16)
}
