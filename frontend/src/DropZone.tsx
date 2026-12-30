import { FileCheck2, FileX, FolderOpen, Upload } from "lucide-react";
import { useId, useRef, useState, type DragEvent } from "react";

interface DropZoneProps {
  label: string; // names the input, for screen readers and tests
  title: string; // what to drop
  hint: string; // which files
  accept: string;
  multiple?: boolean;
  folder?: boolean; // also offers to pick a folder
  required?: boolean;
  invalid?: boolean; // the file was chosen, but cannot be used
  files: File[];
  onFiles: (files: File[]) => void;
}

/** Where files are dropped or picked, instead of the bare input of the browser. */
export function DropZone({
  label,
  title,
  hint,
  accept,
  multiple = false,
  folder = false,
  required = false,
  invalid = false,
  files,
  onFiles,
}: DropZoneProps) {
  const id = useId();
  const folderRef = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const drop = (event: DragEvent) => {
    event.preventDefault();
    setOver(false);
    const dropped = Array.from(event.dataTransfer.files);
    if (dropped.length) onFiles(multiple ? dropped : dropped.slice(0, 1));
  };
  const chosen =
    files.length === 0
      ? null
      : files.length === 1
        ? files[0].name
        : `${files.length} files`;
  return (
    <div
      className={`drop-zone${over ? " over" : ""}${chosen ? (invalid ? " invalid" : " chosen") : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={drop}
    >
      <label htmlFor={id} className="drop-zone-main">
        {chosen ? invalid ? <FileX aria-hidden /> : <FileCheck2 aria-hidden /> : <Upload aria-hidden />}
        <span className="drop-zone-title">{chosen ?? title}</span>
        <span className="drop-zone-hint">
          {chosen ? "Drop or click to choose again" : hint}
        </span>
      </label>
      <input
        id={id}
        className="visually-hidden"
        type="file"
        aria-label={label}
        aria-invalid={invalid || undefined}
        accept={accept}
        multiple={multiple}
        required={required && !files.length}
        onChange={(e) => e.target.files?.length && onFiles(Array.from(e.target.files))}
      />
      {folder && (
        <>
          <button
            type="button"
            className="button small"
            onClick={() => folderRef.current?.click()}
          >
            <FolderOpen aria-hidden /> Choose a folder
          </button>
          <input
            ref={folderRef}
            className="visually-hidden"
            type="file"
            aria-label={`${label}, as a folder`}
            tabIndex={-1}
            // @ts-expect-error: not in the types of React, but in every browser
            webkitdirectory=""
            onChange={(e) => e.target.files?.length && onFiles(Array.from(e.target.files))}
          />
        </>
      )}
    </div>
  );
}
