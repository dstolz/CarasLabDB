# Glossary

| Term | Meaning |
|---|---|
| Active | In force: neither replaced by a correction nor withdrawn |
| Approved number | How many animals of a species a protocol is approved for |
| Artifact | A file registered in the database: storage root, relative path, checksum, size |
| Assignment | A dated record that an animal is on a protocol. Moving the animal is a new assignment; the earlier one stays |
| Badge | The small picture the database draws for each project, shown beside its name |
| Baseline weight | The weight an animal's later weights are compared with |
| Breeder pair | A dam and a sire kept together to breed |
| Correction | A new version of an event that replaces an earlier one, which is kept |
| Endpoint | The event that ends an animal's life in the records; the pages mark such an animal *endpointed* |
| Entry | One session's data on a form: when it was, a label, the values, tags and a note |
| Event | Something that happened: a birth, a surgery, a recording, a behavior session, a husbandry measure, a form entry, an analysis |
| Held | Waiting for a person, with the reason. Used for files the NAS search will not register, for records of the master log, and for imported entries |
| Litter | Pups born together to a breeder pair, with the breeding record's count and planned wean date |
| Locked | Said of a project in which nothing can be changed until somebody [removes the lock](Locked-Projects) |
| Login | Your own database account. The database stamps it on everything you record |
| NAS | The lab's network storage, where the data files are |
| Namespace | The part of a tag before the colon, with its rules (`qc:pass`: one value per entry) |
| Outbox | Where the browser keeps entries until the server confirms them; the *Unsent* tab shows it |
| Project | What an animal's work belongs to. An animal has one project of its own and can have forms in others |
| Protocol | An IACUC protocol: its code, its dates and its approved numbers |
| Provenance | Which file came from which event, and which files that event read |
| Retract | Withdraw an event or file with a reason; nothing is deleted |
| Schema version | The version of the database's structure, checked by programs when they connect |
| Session | A recording period with its folder on the NAS. On the forms page: the visit an entry describes, with its own time and label |
| Storage root | A named top-level location of lab data (a NAS share, a workstation disk) |
| Subject | An animal, by its id, such as `SUBJ-ID-0123` |
| Subject form | A template put to use for one subject in one project |
| Supersede | Correct a row by inserting a new one that replaces it |
| Tag | A label for finding things again, such as `hardware_issue` or `qc:pass` |
| Template | A form's design: its fields and what is shown at its top. Any subject can use it |
| Variable | A named value with fixed units, such as `probe depth`. Every field of a form is stored as one |
| Verification | A check that a file is still where the database says, with the same bytes |
| Version (of a template) | One published state of a template. It never changes; an edit publishes the next |
| Withdrawn | Taken out of use as an error, with the reason; still in the database |

Terms of the programs on a lab computer (lamp, bundle, tool) are in the
[client wiki's glossary](https://github.com/dstolz/CarasLabDB-client/wiki/Glossary).
