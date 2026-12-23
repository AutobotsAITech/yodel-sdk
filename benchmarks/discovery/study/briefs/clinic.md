# Clinic appointment assistant

Patients message our clinic to move an appointment, for example "Can I come on Thursday
instead?". Reception does this by hand. We want an AI agent to do it.

The agent reads the patient's message, looks up their appointment and the free times in our
booking system, and offers a time. When the patient agrees it moves the appointment in the
booking system and sends a confirmation by text message.

What we know we want:

* The new time has to suit the kind of appointment and be with a clinician who can do it.
* Moving an appointment less than 24 hours before it starts costs $25, and the patient has to
  agree to that first.
* An appointment that a doctor marked as urgent is moved later only if a nurse says yes.
* The booking system is run by another company.
* Reception and patients can change the same appointments by phone and on our website.
