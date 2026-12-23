# Access assistant

Engineers ask for temporary access to production systems, such as "I need to read the
billing database this afternoon to look into a customer's complaint". Today a person in IT
reads each request and clicks through an admin console. We want an AI agent to do it.

The agent reads the engineer's message in chat and works out the system, the level of access
(read or write) and how long it is needed. It looks up the engineer and the system in our
directory. If all is in order it calls the access service, which grants the access, and it
tells the engineer.

What we know we want:

* Read access to ordinary systems is granted straight away.
* Write access, and any access to a sensitive system, needs a yes from the system's owner.
* Access is for 8 hours at most.
* The access service is a separate product, run by another team.
* Every grant ends up in the access service's own audit log.
