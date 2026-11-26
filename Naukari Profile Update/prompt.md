Build a Python automation script that automatically updates my Naukri.com resume/profile at a configurable interval.

## Objective

The script should use an already-installed Chromium browser where I am already logged into my Naukri account.

It should periodically open my Naukri profile, upload the latest resume file, and finish the process automatically.

## Browser

- Use Chromium.
- The Chromium browser already has an active/logged-in Naukri session.
- Do NOT ask me to log in again.
- Reuse the existing Chromium user profile/session so that the Naukri login remains available.
- Prefer Playwright for browser automation. Selenium can be used only if there is a strong reason.

## Naukri Profile URL

Open:

https://www.naukri.com/mnjuser/profile?id=

The script should navigate directly to this URL.

## Resume Upload Flow

On the profile page:

1. Locate the resume upload/update section.
2. Find the element with the CSS class:

   `.uploadBtn`

3. Click the `.uploadBtn` element to open the resume upload/file-selection functionality.

The relevant UI looks like the screenshot I provided.

4. Once the file-selection dialog is opened, select the PDF:

   `Aman_Resume.pdf`

5. The resume file location must NOT be hardcoded directly in the Python source code.
6. Put the resume path in a configuration/properties file.

Example:

`config.properties`

```properties
resume_path=/path/to/Aman_Resume.pdf
interval_minutes=60
profile_url=https://www.naukri.com/mnjuser/profile?id=
browser_user_data_dir=/path/to/chromium/profile