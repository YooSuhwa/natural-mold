/** Keep scene options when a verification run is given the gateway or the former studio URL. */
export function officeStudioUrl(input) {
  const url = new URL(input);
  url.pathname = "/office/studio";
  return url.href;
}
