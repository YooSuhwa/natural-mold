export function officeStudioUrl(input) {
  const url = new URL(input);
  url.pathname = "/office/studio";
  return url.href;
}
