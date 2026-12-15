// System MSAA bridge. No clipboard, global input, injection or process memory.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using Accessibility;
using Microsoft.Win32.SafeHandles;

public static class BridgeAccessibility {
 // These private RCWs belong to one synchronous helper invocation. Never
 // release an RCW while a call is in flight, share it with another invocation,
 // or let it escape in a result. FinalRelease is once per RCW, not per alias.
 sealed class ReferenceIdentity:IEqualityComparer<object> {
  public new bool Equals(object left,object right){return Object.ReferenceEquals(left,right);}
  public int GetHashCode(object value){return RuntimeHelpers.GetHashCode(value);}
 }
 sealed class ComScope:IDisposable {
  readonly HashSet<object> seen=new HashSet<object>(new ReferenceIdentity());
  readonly List<object> owned=new List<object>();
  readonly Func<object,bool> isCom;readonly Action<object> release;
  bool disposed;
  public ComScope():this(Marshal.IsComObject,delegate(object value){Marshal.FinalReleaseComObject(value);}){}
  public ComScope(Func<object,bool> isCom,Action<object> release){this.isCom=isCom;this.release=release;}
  public object Track(object value){
   if(disposed)throw new ObjectDisposedException("ComScope");
   if(value!=null && isCom(value) && seen.Add(value))owned.Add(value);
   return value;
  }
  public void Dispose(){
   if(disposed)return;disposed=true;
   List<Exception> errors=new List<Exception>();
   // Parents enter before objects obtained from them. Keep all aliases alive
   // until the operation finishes, then release children before their parents.
   for(int i=owned.Count-1;i>=0;i--)try{release(owned[i]);}catch(Exception error){errors.Add(error);}
   owned.Clear();seen.Clear();
   if(errors.Count!=0)throw new AggregateException("Accessibility COM cleanup failed",errors);
  }
 }
 static readonly object invocationGate=new object();
 [ThreadStatic] static ComScope currentScope;
 [ThreadStatic] static HcpOwners currentOwners;
 static object Own(object value){
  if(currentScope==null)throw new InvalidOperationException("Accessibility COM access requires an invocation scope");
  return currentScope.Track(value);
 }
 static void ManagedResult(object value,HashSet<object> seen){
  if(value==null || value is string || value.GetType().IsPrimitive || value is decimal)return;
  if(Marshal.IsComObject(value)){Own(value);throw new InvalidOperationException("Accessibility result cannot contain a COM object");}
  if(!seen.Add(value))throw new InvalidOperationException("Accessibility result contains a container cycle");
  try{
   IDictionary dictionary=value as IDictionary;
   if(dictionary!=null){foreach(DictionaryEntry item in dictionary){ManagedResult(item.Key,seen);ManagedResult(item.Value,seen);}return;}
   IEnumerable list=value as IEnumerable;
   if(list!=null){foreach(object item in list)ManagedResult(item,seen);return;}
   throw new InvalidOperationException("Accessibility result contains an unsupported managed object");
  }finally{seen.Remove(value);}
 }
 static object InvokeOwned(Func<object> operation){
  lock(invocationGate){
   if(currentScope!=null)throw new InvalidOperationException("Nested accessibility invocations are unsupported");
   ComScope scope=new ComScope();object result=null;Exception failure=null;
   currentScope=scope;
   try{result=operation();ManagedResult(result,new HashSet<object>(new ReferenceIdentity()));}
   catch(Exception error){failure=error;}
   finally{
    currentScope=null;
    try{scope.Dispose();}catch(Exception cleanup){failure=failure==null?cleanup:new AggregateException("Accessibility operation and COM cleanup failed",failure,cleanup);}
    HcpOwners owners=currentOwners;currentOwners=null;
    try{if(owners!=null)owners.Dispose();}catch(Exception cleanup){failure=failure==null?cleanup:new AggregateException("Accessibility operation and ownership cleanup failed",failure,cleanup);}
   }
   if(failure!=null)throw failure;
   return result;
  }
 }
 [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h,out uint p);
 [DllImport("user32.dll")] static extern IntPtr GetParent(IntPtr h);
 [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr h);
 [DllImport("user32.dll")] static extern bool IsChild(IntPtr p,IntPtr h);
 [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr h,StringBuilder s,int n);
 [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetClassName(IntPtr h,StringBuilder s,int n);
 [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h,uint m,UIntPtr w,IntPtr l);
 [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h,uint m,UIntPtr w,IntPtr l,uint flags,uint timeout,out UIntPtr result);
 [DllImport("user32.dll")] static extern bool ScreenToClient(IntPtr h,ref Point p);
 [StructLayout(LayoutKind.Sequential)] struct Point {public int X,Y;}
 [StructLayout(LayoutKind.Sequential)] struct ScrollInfo {
  public uint Size,Mask;
  public int Min,Max;
  public uint Page;
  public int Position,Track;
 }
 [DllImport("user32.dll")] static extern bool GetScrollInfo(IntPtr target,int bar,ref ScrollInfo info);
 [DllImport("oleacc.dll")] static extern int AccessibleObjectFromWindow(IntPtr h,uint id,ref Guid iid,[MarshalAs(UnmanagedType.Interface)]out IAccessible obj);
 [DllImport("oleacc.dll")] static extern int AccessibleChildren(IAccessible o,int start,int count,[Out,MarshalAs(UnmanagedType.LPArray,SizeParamIndex=2)]object[] children,out int obtained);
 [StructLayout(LayoutKind.Sequential)] struct OwnerProcess {public uint Id,StartLow,StartHigh;}
 [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)] struct OwnerInfo {
  public OwnerProcess Process;
  [MarshalAs(UnmanagedType.ByValTStr,SizeConst=256)] public string Application;
  [MarshalAs(UnmanagedType.ByValTStr,SizeConst=64)] public string Service;
  public uint Type,Status,Session;
  public int Restartable;
 }
 [DllImport("rstrtmgr.dll",CharSet=CharSet.Unicode,ExactSpelling=true)] static extern uint RmStartSession(out uint handle,uint flags,StringBuilder key);
 [DllImport("rstrtmgr.dll",CharSet=CharSet.Unicode,ExactSpelling=true)] static extern uint RmRegisterResources(uint handle,uint fileCount,
  [MarshalAs(UnmanagedType.LPArray,ArraySubType=UnmanagedType.LPWStr,SizeParamIndex=1)] string[] files,uint appCount,IntPtr apps,uint serviceCount,IntPtr services);
 [DllImport("rstrtmgr.dll")] static extern uint RmGetList(uint handle,out uint required,ref uint count,[In,Out] OwnerInfo[] entries,out uint reason);
 [DllImport("rstrtmgr.dll")] static extern uint RmEndSession(uint handle);
 [StructLayout(LayoutKind.Sequential)] struct FileInfoByHandle {
  public uint Attributes,CreatedLow,CreatedHigh,AccessLow,AccessHigh,WriteLow,WriteHigh,Volume,SizeHigh,SizeLow,Links,IndexHigh,IndexLow;
 }
 [DllImport("kernel32.dll",CharSet=CharSet.Unicode,ExactSpelling=true)] static extern SafeFileHandle CreateFileW(
  string path,uint access,uint sharing,IntPtr security,uint disposition,uint flags,IntPtr template);
 [DllImport("kernel32.dll")] static extern bool GetFileInformationByHandle(SafeFileHandle file,out FileInfoByHandle info);
 sealed class HcpFile {
  public readonly string Path;
  readonly uint volume;
  readonly ulong index;
  public HcpFile(string path,FileInfoByHandle info){Path=path;volume=info.Volume;index=((ulong)info.IndexHigh<<32)|info.IndexLow;}
  public bool Same(HcpFile other){
   return other!=null && String.Equals(Path,other.Path,StringComparison.OrdinalIgnoreCase)
    && volume==other.volume && index==other.index;
  }
 }
 sealed class HcpOwners:IDisposable {
  readonly uint handle;
  public readonly HcpFile File;
  public HcpOwners(HcpFile file){
   File=file;
   uint error=RmStartSession(out handle,0,new StringBuilder(33));
   if(error!=0)throw new Exception("Cannot start HCP ownership query: "+error);
   error=RmRegisterResources(handle,1,new[]{file.Path},0,IntPtr.Zero,0,IntPtr.Zero);
   if(error!=0){Dispose();throw new Exception("Cannot register exact HCP path: "+error);}
  }
  public bool Matches(int pid){
   uint required,count=1,reason;
   OwnerInfo[] found=new OwnerInfo[1];
   if(RmGetList(handle,out required,ref count,found,out reason)!=0 || count!=1 || found[0].Process.Id!=pid)return false;
   OwnerProcess owner=found[0].Process;
   long start=((long)owner.StartHigh<<32)|owner.StartLow;
   using(Process process=Process.GetProcessById(pid))
    return !process.HasExited && String.Equals(process.ProcessName,"AutoShop",StringComparison.OrdinalIgnoreCase)
     && process.StartTime.ToFileTimeUtc()==start;
  }
  public void Dispose(){
   uint error=RmEndSession(handle);
   if(error!=0)throw new Exception("Cannot end HCP ownership query: "+error);
  }
 }

 static HcpFile UniqueHcp(string project){
  DirectoryInfo directory=new DirectoryInfo(project);
  for(DirectoryInfo part=directory;part!=null;part=part.Parent)
   if((part.Attributes&FileAttributes.ReparsePoint)!=0)return null;
  string result=null;
  foreach(FileInfo file in directory.GetFiles()){
   if(!String.Equals(file.Extension,".hcp",StringComparison.OrdinalIgnoreCase))continue;
   if(result!=null || (file.Attributes&FileAttributes.ReparsePoint)!=0)return null;
   result=file.FullName;
  }
  if(result==null)return null;
  // Metadata-only handle, shared with the IDE's existing HCP handle.
  using(SafeFileHandle file=CreateFileW(result,0,7,IntPtr.Zero,3,0x00200000,IntPtr.Zero)){
   FileInfoByHandle info;
   if(file.IsInvalid || !GetFileInformationByHandle(file,out info) || info.Links!=1
      || (info.Attributes&0x410)!=0)return null;
   return new HcpFile(result,info);
  }
 }

 static bool CaptionMatches(IntPtr main,int pid,string title,string project,bool requireDocument){
  if(title.StartsWith("AutoShop ",StringComparison.OrdinalIgnoreCase) && (
      title.IndexOf("  "+project+" - [",StringComparison.OrdinalIgnoreCase)>=0 ||
      (!requireDocument && title.EndsWith("  "+project,StringComparison.OrdinalIgnoreCase))))return true;
  const string prefix="AutoShop V4.12.0.3  ";
  int suffix=title.LastIndexOf(" - [",StringComparison.Ordinal);
  if(!title.StartsWith(prefix,StringComparison.Ordinal) || suffix<=prefix.Length || title.Length<=suffix+5 || !title.EndsWith("]",StringComparison.Ordinal))return false;
  string visible=title.Substring(prefix.Length,suffix-prefix.Length);
  int ellipsis=visible.IndexOf("...",StringComparison.Ordinal);
  if(ellipsis<=0 || ellipsis+3>=visible.Length || visible.IndexOf("...",ellipsis+3,StringComparison.Ordinal)>=0)return false;
  if(project.Length<=visible.Length-3 || !project.StartsWith(visible.Substring(0,ellipsis),StringComparison.OrdinalIgnoreCase)
     || !project.EndsWith(visible.Substring(ellipsis+3),StringComparison.OrdinalIgnoreCase))return false;
  HcpFile hcp=UniqueHcp(project);
  if(hcp==null || currentScope==null)return false;
  if(currentOwners==null)currentOwners=new HcpOwners(hcp);
  if(!currentOwners.File.Same(hcp) || !currentOwners.Matches(pid))return false;
  uint current;GetWindowThreadProcessId(main,out current);
  return current==pid && Text(main)==title && hcp.Same(UniqueHcp(project));
 }
 sealed class Node {
  public IAccessible Object; public object Id;
  public Node(IAccessible o,object id){Object=o;Id=id;}
  public string Name{get{return Object.get_accName(Id)??"";}}
  public string Value{get{return Object.get_accValue(Id)??"";}}
  public int Role{get{return Convert.ToInt32(Own(Object.get_accRole(Id)));}}
  public int State{get{return Convert.ToInt32(Own(Object.get_accState(Id)));}}
  IAccessible Client(){return (int)Id==0?Object:Own(Object.get_accChild(Id)) as IAccessible;}
  public int ChildCount{get{IAccessible obj=Client();return obj==null?0:obj.accChildCount;}}
  public Node ChildAt(int index){
   IAccessible obj=Client();
   if(obj==null || index<0 || index>=obj.accChildCount)throw new Exception("Child index is outside bounds");
   object[] items=new object[1];int got;
   int hr=AccessibleChildren(obj,index,1,items,out got);
   foreach(object item in items)Own(item);
   Marshal.ThrowExceptionForHR(hr);
   if(got!=1)throw new Exception("Accessibility child enumeration is incomplete");
   if(items[0] is IAccessible)return new Node((IAccessible)items[0],0);
   if(items[0] is int)return new Node(obj,items[0]);
   throw new Exception("Unsupported accessibility child");
  }
  public List<Node> Children(){
   IAccessible obj=Client();
   List<Node> list=new List<Node>();if(obj==null)return list;
   int count=obj.accChildCount;if(count<0 || count>10000)throw new Exception("Unexpected accessibility child count");
   object[] items=new object[count];int got;int hr=AccessibleChildren(obj,0,count,items,out got);
   foreach(object item in items)Own(item);
   Marshal.ThrowExceptionForHR(hr);
   if(got<0 || got>count)throw new Exception("Invalid accessibility child enumeration count");
   for(int i=0;i<got;i++) {
    if(items[i] is IAccessible)list.Add(new Node((IAccessible)items[i],0));
    else if(items[i] is int)list.Add(new Node(obj,items[i]));
   }
   return list;
  }
  public List<Node> ChildRange(int offset,int limit){
   IAccessible obj=Client();int count=obj==null?0:obj.accChildCount;
   if(offset<0 || limit<1 || offset>count-limit)throw new Exception("Accessibility range is outside bounds");
   object[] items=new object[limit];int got;
   int hr=AccessibleChildren(obj,offset,limit,items,out got);
   foreach(object item in items)Own(item);
   Marshal.ThrowExceptionForHR(hr);
   if(got!=limit || obj.accChildCount!=count)throw new Exception("Accessibility range changed during enumeration");
   var result=new List<Node>(limit);
   foreach(object item in items){
    if(item is IAccessible)result.Add(new Node((IAccessible)item,0));
    else if(item is int)result.Add(new Node(obj,item));
    else throw new Exception("Unsupported accessibility child in range");
   }
   return result;
  }
 }
 static string Text(IntPtr h){StringBuilder b=new StringBuilder(8192);GetWindowText(h,b,b.Capacity);return b.ToString();}
 static string Class(IntPtr h){StringBuilder b=new StringBuilder(256);GetClassName(h,b,b.Capacity);return b.ToString();}
 static Node Root(IntPtr h){Guid iid=new Guid("618736e0-3c3d-11cf-810c-00aa00389b71");IAccessible o;int hr=AccessibleObjectFromWindow(h,0xfffffffc,ref iid,out o);Own(o);Marshal.ThrowExceptionForHR(hr);if(o==null)throw new Exception("Accessibility root is missing");return new Node(o,0);}
 static UIntPtr Message(IntPtr h,uint m,UIntPtr w,IntPtr l){UIntPtr value;if(SendMessageTimeout(h,m,w,l,2,1500,out value)==IntPtr.Zero)throw new Exception("Control message timed out");return value;}
 static void Validate(IntPtr main,IntPtr target,int pid,string project,string program,bool tree){
  uint p;GetWindowThreadProcessId(main,out p);if(p!=pid)throw new Exception("Main process changed");
  GetWindowThreadProcessId(target,out p);if(p!=pid || !IsChild(main,target))throw new Exception("Target process/parent changed");
  string title=Text(main);
  if(!CaptionMatches(main,pid,title,project,false))throw new Exception("Project title or exact HCP ownership changed");
  if(!IsWindowEnabled(main))throw new Exception("AutoShop modal dialog is open");
  if(tree){
   if(Class(target)!="SysTreeView32")throw new Exception("Expected project tree");
   bool pane=false;for(IntPtr a=GetParent(target);a!=IntPtr.Zero && a!=main;a=GetParent(a))if(Text(a)=="\u5de5\u7a0b\u7ba1\u7406")pane=true;
   if(!pane)throw new Exception("Tree is outside project management pane");
  }else{
   if(Class(target)!="VSFlexGrid8N")throw new Exception("Unsupported variable grid");
   bool match=false;for(IntPtr a=GetParent(target);a!=IntPtr.Zero && a!=main;a=GetParent(a)){
    if(Class(GetParent(a))=="MDIClient" && (Text(a)==program || Text(a)==program+"*" || Text(a)==program+" *"))match=true;
   }
   if(!match)throw new Exception("Grid is outside requested program");
  }
 }
 sealed class GridSource:IBridgeGridSource {
  readonly Node root;List<Node> children;
  readonly bool physicalSparse;
  readonly int rowPageSize;
  readonly Dictionary<int,List<Node>> rowPages;
  readonly Dictionary<int,Node> physicalCells=new Dictionary<int,Node>();
  readonly Dictionary<int,List<Node>> cells=new Dictionary<int,List<Node>>();
  readonly Dictionary<int,Node> fullNames=new Dictionary<int,Node>();
  public GridSource(Node root){this.root=root;}
  public GridSource(Node root,bool physicalSparse){this.root=root;this.physicalSparse=physicalSparse;}
  public GridSource(Node root,int rowPageSize){this.root=root;this.rowPageSize=rowPageSize;rowPages=new Dictionary<int,List<Node>>();}
  public int ChildCount{get{return root.ChildCount;}}
  static List<Node> Snapshot(Node parent){
   int count=parent.ChildCount;
   List<Node> result=parent.Children();
   if(result.Count!=count || parent.ChildCount!=count)throw new Exception("Accessibility children changed during snapshot");
   return result;
  }
  Node Child(int index){
   if(rowPageSize>0){
    int start=index/rowPageSize*rowPageSize;List<Node> page;
    if(!rowPages.TryGetValue(start,out page)){
     page=root.ChildRange(start,Math.Min(rowPageSize,root.ChildCount-start));rowPages.Add(start,page);
    }
    if(index<start || index-start>=page.Count)throw new Exception("Child index is outside range snapshot bounds");
    return page[index-start];
   }
   // Experimental per-invocation enumeration profile: real marshaller-returned
   // Nodes only. Counts and field properties stay live, never native-filled.
   if(children==null)children=Snapshot(root);
   if(index<0 || index>=children.Count)throw new Exception("Child index is outside snapshot bounds");
   return children[index];
  }
  public Node Cell(int child,int column){
   if(physicalSparse){
    int key=child*32+column;Node value;if(physicalCells.TryGetValue(key,out value))return value;
    Node parent=Child(child);int count=parent.ChildCount;
    if(column<0 || column>=count)throw new Exception("Physical sparse column is outside bounds");
    value=parent.ChildAt(column);
    if(parent.ChildCount!=count)throw new Exception("Physical sparse row count changed during range snapshot");
    // Cache only the actual marshalled Node. Every property remains live.
    physicalCells.Add(key,value);return value;
   }
   List<Node> row;
   if(cells.TryGetValue(child,out row)){
    if(column<0 || column>=row.Count)throw new Exception("Cell column is outside snapshot bounds");
    return row[column];
   }
   // Expanded monitor members only contribute their real full-name field to
   // the declaration proof. Ask AccessibleChildren for that actual one-item
   // range instead of materializing seventeen unused COM interfaces per row.
   // ChildAt returns the marshaller's Node/child ID; no IDs are inferred.
   if(column==17){
    Node value;if(fullNames.TryGetValue(child,out value))return value;
    Node parent=Child(child);int count=parent.ChildCount;
    if(column>=count)throw new Exception("Cell column is outside snapshot bounds");
    value=parent.ChildAt(column);
    if(parent.ChildCount!=count)throw new Exception("Accessibility children changed during range snapshot");
    fullNames.Add(child,value);return value;
   }
   row=Snapshot(Child(child));cells.Add(child,row);
   if(column<0 || column>=row.Count)throw new Exception("Cell column is outside snapshot bounds");
   return row[column];
  }
  public int Role(int child){return Child(child).Role;}
  public string Name(int child){return Child(child).Name;}
  public int CellCount(int child){return Child(child).ChildCount;}
  public int CellRole(int child,int column){return Cell(child,column).Role;}
  public string CellName(int child,int column){return Cell(child,column).Name;}
  public string Value(int child,int column){return Cell(child,column).Value;}
 }
 static void TreeFind(Node n,string program,List<Node> found,int depth,ref int count){
  if(depth>32 || ++count>10000)throw new Exception("Project tree exceeds bounds");
  if(n.Role==36 && n.Name==program)found.Add(n);
  foreach(Node c in n.Children())TreeFind(c,program,found,depth+1,ref count);
 }
 static void CollectTreeNames(Node n,List<string> names,int depth,ref int count){
  if(depth>32 || ++count>10000)throw new Exception("Project tree exceeds bounds");
  if(n.Role==36)names.Add(n.Name);
  foreach(Node c in n.Children())CollectTreeNames(c,names,depth+1,ref count);
 }
 static void InventoryTreeItems(IntPtr target,Node root,UIntPtr item,UIntPtr parentItem,int parent,int depth,List<object> nodes,HashSet<ulong> seen){
  while(item!=UIntPtr.Zero){
   if(depth>32 || nodes.Count>=10000 || !seen.Add(item.ToUInt64()))throw new Exception("Project tree traversal exceeds bounds or repeats an item");
   IntPtr handle=new IntPtr(unchecked((long)item.ToUInt64()));
   if(Message(target,0x110a,new UIntPtr(3),handle)!=parentItem)throw new Exception("Project tree parent changed during traversal");
   UIntPtr mapped=Message(target,0x112b,item,IntPtr.Zero);ulong id=mapped.ToUInt64();
   if(id==0 || id>Int32.MaxValue)throw new Exception("Project tree accessibility mapping is unavailable");
   Node node=new Node(root.Object,(int)id);int role=node.Role;
   if(role!=36)throw new Exception("Project tree item has an unsupported accessibility role");
   int index=nodes.Count;
   nodes.Add(new Dictionary<string,object>{{"index",index},{"parent",parent},{"depth",depth},{"name",node.Name},{"role",role},{"state",node.State},{"accessibility_id",(int)id}});
   UIntPtr child=Message(target,0x110a,new UIntPtr(4),handle);
   InventoryTreeItems(target,root,child,item,index,depth+1,nodes,seen);
   item=Message(target,0x110a,new UIntPtr(1),handle);
  }
 }
 static void Click(IntPtr target,Node cell,bool twice){
  int x,y,w,h;cell.Object.accLocation(out x,out y,out w,out h,cell.Id);
  if(w<=2 || h<=2 || (cell.State&0x18000)!=0)throw new Exception("Target node/cell is offscreen; reveal it first");
  int sx=x+w/2,sy=y+h/2;
  int gx,gy,gw,gh;Node gridRoot=Root(target);gridRoot.Object.accLocation(out gx,out gy,out gw,out gh,0);
  if(sx<gx || sy<gy || sx>=gx+gw || sy>=gy+gh)throw new Exception("Target geometry outside control");
  object hit=Own(Root(target).Object.accHitTest(sx,sy));
  IAccessible hitObject=hit as IAccessible;
  // This grid reports its row/root for hit tests, not the cell. Its actual
  // selected-cell state must be checked in a subsequent request before F2.
  if(twice && hitObject==null) {
   if(!(hit is int))throw new Exception("Cannot verify hit test");
   Node hitNode=new Node(Root(target).Object,hit);
   if(hitNode.Name!=cell.Name)throw new Exception("Hit test identity mismatch");
  }else if(twice){
   Node hitNode=new Node(hitObject,0);
   if(hitNode.Name!=cell.Name || (!twice && hitNode.Value!=cell.Value))throw new Exception("Hit test identity/value mismatch");
  }
  Point p=new Point{X=sx,Y=sy};if(!ScreenToClient(target,ref p) || p.X<0 || p.Y<0 || p.X>32767 || p.Y>32767)throw new Exception("Invalid target geometry");
  IntPtr pos=new IntPtr(p.X|(p.Y<<16));
  uint[] messages=twice?new uint[]{0x201,0x202,0x203,0x202}:new uint[]{0x201,0x202};
  foreach(uint msg in messages)if(!PostMessage(target,msg,new UIntPtr(msg==0x202?0u:1u),pos))throw new Exception("Targeted click post failed");
 }
 static List<Node> FindCells(Node root,string variable,string column,string expected,out BridgeGridReader.CellAddress address){
  GridSource source=new GridSource(root);
  address=BridgeGridReader.Find(source,variable,column,expected);
  // Find validates the logical declaration value. Geometry and selected state
  // must use its name-joined physical row, whose left-side Value may be blank.
  return new List<Node>{source.Cell(address.DisplayChild,address.Column)};
 }
 static bool HorizontalPosition(IntPtr target,out int position,out long end){
  ScrollInfo info=new ScrollInfo{Size=(uint)Marshal.SizeOf(typeof(ScrollInfo)),Mask=7};
  bool read=GetScrollInfo(target,0,ref info);
  position=info.Position;
  end=Math.Max((long)info.Min,(long)info.Max-info.Page+1);
  return read && info.Page>0 && info.Max>=info.Min && position>=info.Min && position<=end;
 }
 static Node RevealCell(IntPtr target,string variable,string column,string expected,Action validate=null){
  Node root=Root(target);BridgeGridReader.CellAddress address;
  List<Node> found=FindCells(root,variable,column,expected,out address);
  int count=root.ChildCount;
  for(int i=0;i<64;i++) {
   if(i>0){
    root=Root(target);GridSource source=new GridSource(root);
    if(root.ChildCount!=count)throw new Exception("Grid size changed while revealing cell");
    Node value=source.Cell(address.Child,address.Column);
    string key=variable.StartsWith("#row:",StringComparison.Ordinal)?"":variable;
    if(value.Name!=column || value.Value!=expected || source.Cell(address.Child,address.KeyColumn).Value!=key)throw new Exception("Declaration changed during reveal");
    if(address.FullNameColumn>=0 && source.Cell(address.DisplayChild,address.FullNameColumn).Value!=key)throw new Exception("Physical row identity changed during reveal");
    found=new List<Node>{source.Cell(address.DisplayChild,address.Column)};
   }
   if(found.Count!=1)throw new Exception("Cell changed during reveal");
   Node cell=found[0];
   if(validate!=null)validate();
   if(RevealStep(target,cell,root))return cell;
   System.Threading.Thread.Sleep(20);
  }
  throw new Exception("Could not reveal variable cell by targeted scrolling");
 }
 static bool RevealStep(IntPtr target,Node cell,Node grid,bool accelerated=false){
   int x,y,w,h,gx,gy,gw,gh;cell.Object.accLocation(out x,out y,out w,out h,cell.Id);grid.Object.accLocation(out gx,out gy,out gw,out gh,0);
   if(gh<=20)throw new Exception("Variable declaration area is collapsed or too short to show data rows; expand the declaration pane before editing. grid=["+gx+","+gy+","+gw+","+gh+"], cell=["+x+","+y+","+w+","+h+"]");
   int sx=x+w/2,sy=y+h/2;
   if(w>2 && h>2 && sx>=gx && sx<gx+gw && sy>=gy+20 && sy<gy+gh && (cell.State&0x18000)==0)return true;
   if(w<=2 || h<=2){
    // VSFlexGrid clips a declaration cell at the right edge and can report
    // a negative width ending exactly there. A collapsed or hidden column
    // lacks this geometry and must not trigger a click or a guessed scroll.
    long edge=(long)gx+gw;
    if(w<=2 && h>2 && sy>=gy+20 && sy<gy+gh && (cell.State&0x18000)!=0
        && (long)x>=edge-2 && (long)x+w==edge){
     int position,after;long end,afterEnd;
     if(!HorizontalPosition(target,out position,out end) || position>=end)
      throw new Exception("Clipped variable column has no remaining horizontal scroll range");
     Message(target,0x114,new UIntPtr(1),IntPtr.Zero);
     if(!HorizontalPosition(target,out after,out afterEnd) || afterEnd!=end || after<=position)
      throw new Exception("Horizontal scroll did not advance the clipped variable column");
     return false;
    }
    throw new Exception("Variable column is hidden");
   }
   // MSAA can flag a partially clipped cell INVISIBLE even while its centre
   // remains in the grid. Choose the reveal axis/direction from actual edges,
   // not that centre, while keeping the strict visible-state return above.
   bool left=x<gx,right=(long)x+w>(long)gx+gw;
   bool above=y<gy+20,below=(long)y+h>(long)gy+gh;
   if(left || right){
    if(left && right && sx>=gx && sx<gx+gw)throw new Exception("Invisible variable cell is wider than the grid; expand the declaration pane before editing");
    Message(target,0x114,new UIntPtr((left && !right) || sx<gx?0u:1u),IntPtr.Zero);
   }else if(above || below){
    if(above && below && sy>=gy+20 && sy<gy+gh)throw new Exception("Invisible variable cell is taller than the data area; expand the declaration pane before editing");
    // ActiveX consumes wheel input itself rather than outer WM_VSCROLL.
    int packed=((gx+gw/2)&0xffff)|(((gy+gh/2)&0xffff)<<16);
    bool up=(above && !below) || sy<gy+20;
    int distance=up?gy+20-y:y+h-(gy+gh);
    int notches=accelerated?Math.Max(1,Math.Min(120,distance/Math.Max(h,1)/6)):1;
    uint wheel=unchecked((uint)((up?120:-120)*notches<<16));
    Message(target,0x20a,new UIntPtr(wheel),new IntPtr(packed));
   }else throw new Exception("Variable cell is marked invisible/offscreen without a clipped edge; inspect the declaration pane before editing");
  return false;
 }
 static bool VisibleSelection(int state,int x,int y,int w,int h,int gx,int gy,int gw,int gh){
  int sx=x+w/2,sy=y+h/2;
  return (state&2)!=0 && (state&0x18000)==0 && w>2 && h>2 && sx>=gx && sx<gx+gw && sy>=gy+20 && sy<gy+gh;
 }
 static readonly string[] DeviceColumns = {"序号", "变量名", "数据类型", "初始值", "掉电保持", "当前值",
                                             "", "数据值1", "数据值2", "数据值3", "数据值4", "注释"};

 static Node DeviceCommentCell(Node root, string address, string ordinal, bool nameCell) {
  int index;
  if (String.IsNullOrEmpty(address) || !Int32.TryParse(ordinal, out index) || index < 0)
   throw new Exception("Expected an exact device address and row ordinal");
  int rows = address[0] == 'X' || address[0] == 'Y' ? 1024 : 8000;
  int headerCount = DeviceColumns.Length;
  if (index >= rows || root.ChildCount != headerCount + 1 + rows)
   throw new Exception("Unexpected device area row count");
  for (int column = 0; column < headerCount; column++) {
   Node header = root.ChildAt(column);
   if (header.Role != 25 || header.Name != DeviceColumns[column])
    throw new Exception("Device table header identity changed");
  }
  Node row = root.ChildAt(headerCount + 1 + index);
  if (row.Role != 28 || row.ChildCount != headerCount)
   throw new Exception("Device table row shape changed");
  Node number = row.ChildAt(0), name = row.ChildAt(1), comment = row.ChildAt(headerCount - 1);
  if (number.Role != 29 || number.Name != DeviceColumns[0] || number.Value != (index + 1).ToString()
      || name.Role != 29 || name.Name != DeviceColumns[1] || name.Value != address
      || comment.Role != 29 || comment.Name != DeviceColumns[headerCount - 1])
   throw new Exception("Exact visible device address or comment cell is unavailable: " + address);
  return nameCell ? name : comment;
 }

 static bool ActiveDeviceCommentEditor(IntPtr grid) {
  bool found = false;
  EnumChildWindows(grid, delegate(IntPtr child, IntPtr unused) {
   found = IsWindowVisible(child) && Class(child).StartsWith("ATL:", StringComparison.Ordinal);
   return !found;
  }, IntPtr.Zero);
  return found;
 }

 static object DeviceComment(string action, IntPtr main, IntPtr grid, int pid, string project, string program,
                             string address, string ordinal, string expected) {
  if (program != "软元件表") throw new Exception("Expected the device table document");
  bool finish = action == "device_comment_finish";
  if (action != "device_comment_read") {
   bool selected = false;
   for (int attempt = 0; attempt < 64; attempt++) {
    Validate(main, grid, pid, project, program, false);
    Node root = Root(grid);
    Node cell = DeviceCommentCell(root, address, ordinal, finish);
    if (finish && !ActiveDeviceCommentEditor(grid)) { selected = true; break; }
    if (cell.Value != expected) throw new Exception("Device cell changed before selection");
    int x, y, width, height;
    cell.Object.accLocation(out x, out y, out width, out height, cell.Id);
    if (width <= 2 && attempt == 0) {
     Message(grid, 0x114, new UIntPtr(finish ? 6u : 7u), IntPtr.Zero);
     System.Threading.Thread.Sleep(30);
     continue;
    }
    if (!RevealStep(grid, cell, root, true)) { System.Threading.Thread.Sleep(20); continue; }
    Click(grid, cell, false);
    WaitForSelection(delegate {
     Validate(main, grid, pid, project, program, false);
     Node current = DeviceCommentCell(Root(grid), address, ordinal, finish);
     return current.Value == expected && (current.State & 2) != 0;
    }, 4000);
    selected = true;
    break;
   }
   if (!selected) throw new Exception("Could not reveal the exact device cell");
  }
  Validate(main, grid, pid, project, program, false);
  Node observed = DeviceCommentCell(Root(grid), address, ordinal, false);
  return new Dictionary<string, object> { {"comment", observed.Value}, {"selected", (observed.State & 2) != 0} };
 }
 static void WaitForSelection(Func<bool> check,int milliseconds){
  if(milliseconds<1 || milliseconds>4000)throw new ArgumentOutOfRangeException("milliseconds");
  Stopwatch selected=Stopwatch.StartNew();
  do{
   if(check())return;
   System.Threading.Thread.Sleep(20);
  }while(selected.ElapsedMilliseconds<milliseconds);
  throw new Exception("Requested cell is not actually selected before timeout");
 }
 static readonly string[] InitialColumns={"变量名","初始值","类型","注释","全名","软元件地址","分配地址"};
 sealed class InitialSource:IBridgeInitialSource {
  readonly Node root;readonly Dictionary<int,Node> rows=new Dictionary<int,Node>();
  readonly Dictionary<int,Node> cells=new Dictionary<int,Node>();
  public InitialSource(Node root){this.root=root;}
  Node Row(int child){Node row;if(!rows.TryGetValue(child,out row)){row=root.ChildAt(child);rows.Add(child,row);}return row;}
  public Node Cell(int child,int column){int key=child*7+column;Node cell;if(!cells.TryGetValue(key,out cell)){cell=Row(child).ChildAt(column);cells.Add(key,cell);}return cell;}
  public int ChildCount{get{return root.ChildCount;}}
  public int Role(int child){return child<7?root.ChildAt(child).Role:Row(child).Role;}
  public string Name(int child){return child<7?root.ChildAt(child).Name:Row(child).Name;}
  public int CellCount(int child){return Row(child).ChildCount;}
  public int CellRole(int child,int column){return Cell(child,column).Role;}
  public string CellName(int child,int column){return Cell(child,column).Name;}
  public string Value(int child,int column){return Cell(child,column).Value;}
  static int Height(Node node){int x,y,w,h;node.Object.accLocation(out x,out y,out w,out h,node.Id);return h;}
  public int RowHeight(int child){return Height(Row(child));}
  public int NameHeight(int child){return Height(Cell(child,0));}
 }
 delegate bool InitialChildCallback(IntPtr child,IntPtr parameter);
 [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent,InitialChildCallback callback,IntPtr parameter);
 [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr target);
 static void AssertNoInitialEditor(IntPtr target){
  bool active=IsWindowVisible(target) && Class(target).StartsWith("ATL:",StringComparison.Ordinal);int visited=0;
  EnumChildWindows(target,delegate(IntPtr child,IntPtr parameter){
   if(++visited>4096)return false;
   if(IsWindowVisible(child) && Class(child).StartsWith("ATL:",StringComparison.Ordinal)){active=true;return false;}
   return true;
  },IntPtr.Zero);
  if(visited>4096)throw new Exception("Initial-value child window inventory exceeds bounds");
  if(active)throw new Exception("An initial-value inline editor is active; finish or cancel it explicitly");
 }
 static void ValidateInitialScope(IntPtr main,IntPtr target,int pid,string project){
  uint actual;GetWindowThreadProcessId(main,out actual);if(actual!=pid)throw new Exception("Initial-value main process changed");
  GetWindowThreadProcessId(target,out actual);string title=Text(main);
  bool supportedTitle=title.StartsWith("AutoShop V4.11.0.5  ",StringComparison.Ordinal) ||
   title.StartsWith("AutoShop V4.12.0.3  ",StringComparison.Ordinal);
  if(actual!=pid || !IsChild(main,target) || Class(target)!="VSFlexGrid8N" || !IsWindowEnabled(main) ||
   !supportedTitle || !CaptionMatches(main,pid,title,project,true))throw new Exception("Initial-value project/control differs");
  bool toolbox=false;for(IntPtr p=GetParent(target);p!=IntPtr.Zero && p!=main;p=GetParent(p))if(Text(p)=="工具箱")toolbox=true;
  if(!toolbox)throw new Exception("Initial-value grid is outside toolbox");
 }
 static void ValidateInitial(IntPtr main,IntPtr target,int pid,string project){
  ValidateInitialScope(main,target,pid,project);
  AssertNoInitialEditor(target);
 }
 public static object ReadInitialPage(long mainValue,long targetValue,int pid,string project,string instance,int offset,int limit){
  return InvokeOwned(delegate{
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);ValidateInitial(main,target,pid,project);
   object result=BridgeInitialGridReader.ReadPage(new InitialSource(Root(target)),instance,offset,limit);
   ValidateInitial(main,target,pid,project);return result;
  });
 }
 [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] static extern IntPtr GetThreadDpiAwarenessContext();
 [DllImport("user32.dll")] static extern IntPtr GetWindowDpiAwarenessContext(IntPtr window);
 [DllImport("user32.dll")] static extern bool AreDpiAwarenessContextsEqual(IntPtr first,IntPtr second);
 [DllImport("user32.dll",SetLastError=true)] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
 [DllImport("user32.dll",SetLastError=true)] static extern bool LogicalToPhysicalPointForPerMonitorDPI(IntPtr window,ref Point point);
 [DllImport("user32.dll")] static extern bool GetPhysicalCursorPos(out Point point);
 [DllImport("user32.dll",SetLastError=true)] static extern bool SetPhysicalCursorPos(int x,int y);
 [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
 [StructLayout(LayoutKind.Sequential)] struct PhysicalMouse {public int X,Y;public uint Data,Flags,Time;public UIntPtr Extra;}
 [StructLayout(LayoutKind.Sequential)] struct PhysicalKey {public ushort Key,Scan;public uint Flags,Time;public UIntPtr Extra;}
 [StructLayout(LayoutKind.Sequential)] struct PhysicalHardware {public uint Message;public ushort Low,High;}
 [StructLayout(LayoutKind.Explicit)] struct PhysicalPayload {
  [FieldOffset(0)]public PhysicalMouse Mouse;[FieldOffset(0)]public PhysicalKey Key;[FieldOffset(0)]public PhysicalHardware Hardware;
 }
 [StructLayout(LayoutKind.Sequential)] struct PhysicalInput {public uint Type;public PhysicalPayload Payload;}
 [DllImport("user32.dll",SetLastError=true)] static extern uint SendInput(uint count,PhysicalInput[] inputs,int size);
 static void PhysicalInitialGuard(IntPtr main,IntPtr target,int pid,string project,string program){
  Validate(main,target,pid,project,program,false);AssertNoInitialEditor(target);
  if(GetForegroundWindow()!=main)throw new Exception("Physical FBI selection requires exact foreground AutoShop main");
  var panes=new List<IntPtr>();int count=0;
  EnumChildWindows(main,delegate(IntPtr child,IntPtr parameter){
   if(++count>4096)return false;if(Text(child)=="工具箱" && IsWindowVisible(child))panes.Add(child);return true;
  },IntPtr.Zero);
  if(count>4096)throw new Exception("Physical FBI toolbox inventory differs");
  // V4.12.0.3 can expose the same docked toolbox as two nested control bars.
  if(panes.Count==2 && Text(main).StartsWith("AutoShop V4.12.0.3  ",StringComparison.Ordinal) &&
   panes.TrueForAll(p=>Class(p).StartsWith("Afx:ControlBar:",StringComparison.Ordinal))){
   if(IsChild(panes[0],panes[1]))panes.RemoveAt(1);
   else if(IsChild(panes[1],panes[0]))panes.RemoveAt(0);
  }
  if(panes.Count>1)throw new Exception("Physical FBI toolbox inventory differs");
  foreach(IntPtr pane in panes)AssertNoInitialEditor(pane);
 }
 static int[] PhysicalInitialCell(IntPtr main,IntPtr target,int pid,string project,string program,int physicalRows,int physicalRow,string instance,string type,string[] expected,out string[] observed,string[] expectedNames=null){
  PhysicalInitialGuard(main,target,pid,project,program);
  Node root=Root(target);GridSource source=new GridSource(root,true);
  string[] names;
  BridgeGridReader.CellAddress address=BridgeGridReader.InstanceSelectionCheckpoint(source,physicalRows,physicalRow,instance,type,expected,out observed,out names);
  if(expectedNames!=null)SamePhysicalNames(names,expectedNames);
  Node cell=source.Cell(address.DisplayChild,1),row=root.ChildAt(address.DisplayChild);
  int x,y,w,h,gx,gy,gw,gh,rx,ry,rw,rh;
  cell.Object.accLocation(out x,out y,out w,out h,cell.Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);row.Object.accLocation(out rx,out ry,out rw,out rh,row.Id);
  int sx=x+w/2,sy=y+h/2;
  if(w<=2 || h<=2 || rw<=2 || rh!=h || y!=ry || (cell.State&0x18000)!=0 || (row.State&0x18000)!=0 ||
   sx<gx || sx>=gx+gw || sy<gy+20 || sy>=gy+gh || sx<rx || sx>=rx+rw || sy<ry || sy>=ry+rh)
   throw new Exception("Physical FBI requested row/name cell is hidden or clipped; no physical action");
  return new int[]{x,y,w,h,gx,gy,gw,gh,rx,ry,rw,rh};
 }
 static void SamePhysicalGeometry(int[] actual,int[] expected){
  if(actual.Length!=expected.Length)throw new Exception("Physical FBI geometry shape changed");
  for(int i=0;i<actual.Length;i++)if(actual[i]!=expected[i])throw new Exception("Physical FBI fresh row/cell/grid geometry changed");
 }
 static void SamePhysicalNames(string[] actual,string[] expected){
  if(actual.Length!=expected.Length)throw new Exception("Physical FBI declaration count changed during reveal");
  for(int i=0;i<actual.Length;i++)if(actual[i]!=expected[i])throw new Exception("Physical FBI declaration names/order changed during reveal");
 }
 public static object PrepareInitialInstanceStep(long mainValue,long targetValue,int pid,string project,string program,string instance,string type,int physicalRows,int physicalRow,string[] expected,string[] expectedNames,string step,bool physicalSelect){
  return InvokeOwned(delegate{
   if(!physicalSelect || (step!="observe" && step!="reveal_one") || expectedNames==null || expectedNames.Length!=physicalRows-2)
    throw new Exception("Physical FBI preparation requires explicit opt-in, observe/reveal_one and complete fixed names");
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue),original=GetThreadDpiAwarenessContext(),targetContext=GetWindowDpiAwarenessContext(target);
   var report=new Dictionary<string,object>{{"schema",1},{"status","initial_instance_preparation_step"},
    {"instance",instance},{"instance_type",type},{"physical_row",physicalRow},{"physical_rows",physicalRows},{"step",step},
    {"before_row",null},{"after_row",null},{"before_names",null},{"after_names",null},{"visible_observed",false},
    {"scroll_attempted_once",false},{"scroll_dispatched_once",false},{"needs_observe",false},
    {"stop",false},{"post_guard_error",null},{"physical_select",true},{"physical_move_attempts",0},{"click_attempts",0},
    {"send_input_calls",0},{"input_events_sent",0},{"automatic_retry",false}};
   bool attempted=false;
   try{
    if(original==IntPtr.Zero || targetContext==IntPtr.Zero || !AreDpiAwarenessContextsEqual(original,targetContext))throw new Exception("Physical FBI preparation caller/target DPI contexts differ");
    PhysicalInitialGuard(main,target,pid,project,program);
    Node root=Root(target);GridSource source=new GridSource(root,true);string[] before,names;
    BridgeGridReader.CellAddress address=BridgeGridReader.InstanceSelectionCheckpoint(source,physicalRows,physicalRow,instance,type,expected,out before,out names);
    report["before_row"]=before;report["before_names"]=names;SamePhysicalNames(names,expectedNames);
    Node cell=source.Cell(address.DisplayChild,1),row=root.ChildAt(address.DisplayChild);
    int x,y,w,h,gx,gy,gw,gh,rx,ry,rw,rh;
    cell.Object.accLocation(out x,out y,out w,out h,cell.Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);row.Object.accLocation(out rx,out ry,out rw,out rh,row.Id);
    int sx=x+w/2,sy=y+h/2;
    bool visible=(cell.State&0x18000)==0 && (row.State&0x18000)==0 && w>2 && h>2 && rw>2 && rh==h && ry==y && sx>=gx && sx<gx+gw && sy>=gy+20 && sy<gy+gh && sx>=rx && sx<rx+rw && sy>=ry && sy<ry+rh;
    report["visible_observed"]=visible;report["cell_rect"]=new int[]{x,y,w,h};report["grid_rect"]=new int[]{gx,gy,gw,gh};report["row_rect"]=new int[]{rx,ry,rw,rh};
    if(step=="reveal_one" && !visible){
     PhysicalInitialGuard(main,target,pid,project,program);
     if(!AreDpiAwarenessContextsEqual(GetThreadDpiAwarenessContext(),original) || !AreDpiAwarenessContextsEqual(GetWindowDpiAwarenessContext(target),targetContext))throw new Exception("Physical FBI DPI changed before one declaration scroll");
     var keys=new Dictionary<string,object>();report["button_modifier_states"]=keys;
     foreach(int key in new int[]{1,2,4,5,6,16,17,18,91,92}){int state=GetAsyncKeyState(key);keys[key.ToString()]=state;if((state&0x8000)!=0)throw new Exception("Physical FBI button/modifier down before declaration scroll");}
     bool alreadyVisible=RevealInitialPoint(target,cell,root,-1,ref attempted);
     report["scroll_attempted_once"]=attempted;report["scroll_dispatched_once"]=attempted;report["needs_observe"]=attempted;
     if(alreadyVisible)throw new Exception("Physical FBI row/cell visibility differs; no scroll dispatched");
    }
    PhysicalInitialGuard(main,target,pid,project,program);
    if(!AreDpiAwarenessContextsEqual(GetThreadDpiAwarenessContext(),original) || !AreDpiAwarenessContextsEqual(GetWindowDpiAwarenessContext(target),targetContext))throw new Exception("Physical FBI DPI changed after preparation step");
    string[] after,afterNames;
    BridgeGridReader.InstanceSelectionCheckpoint(new GridSource(Root(target),true),physicalRows,physicalRow,instance,type,expected,out after,out afterNames);
    report["after_row"]=after;report["after_names"]=afterNames;SamePhysicalNames(afterNames,expectedNames);
   }catch(Exception error){report["stop"]=true;report["post_guard_error"]=error.Message;}
   report["scroll_attempted_once"]=attempted;report["needs_observe"]=attempted;
   return report;
  });
 }
 public static object SelectInitialInstance(long mainValue,long targetValue,int pid,string project,string program,string instance,string type,int physicalRows,int physicalRow,string[] expected,bool physicalSelect,string[] expectedNames=null){
  return InvokeOwned(delegate{
   if(!physicalSelect)throw new Exception("Physical FBI selection requires explicit physical_select opt-in");
   if(expectedNames==null || expectedNames.Length!=physicalRows-2)throw new Exception("Physical FBI selection requires the complete fixed declaration names");
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue),original=GetThreadDpiAwarenessContext(),targetContext=GetWindowDpiAwarenessContext(target);
   if(original==IntPtr.Zero || targetContext==IntPtr.Zero || !AreDpiAwarenessContextsEqual(original,targetContext))throw new Exception("Physical FBI original caller/target DPI contexts differ");
   var report=new Dictionary<string,object>{{"schema",1},{"status","initial_instance_physical_selection_dispatched"},
    {"instance",instance},{"instance_type",type},{"physical_row",physicalRow},{"physical_rows",physicalRows},{"observed_row",null},
    {"physical_move_attempts",0},{"click_attempts",0},{"send_input_calls",0},{"input_events_sent",0},{"context_restored",false},
    {"stop",false},{"post_guard_error",null},{"automatic_retry",false},{"cursor_restore_attempts",0},
    {"original_dpi_context",original.ToInt64()},{"target_dpi_context",targetContext.ToInt64()},
    {"physical_select",true},{"caller_target_dpi_matched",true},{"input_event_flags",new int[]{2,4}},
    {"selection_verified",false},{"selection_verification_scope","caller must read exact toolbox root/type and complete members"}};
   bool changedContext=false;
   try{
    string[] observed,fresh;int[] geometry=PhysicalInitialCell(main,target,pid,project,program,physicalRows,physicalRow,instance,type,expected,out observed,expectedNames);report["observed_row"]=observed;report["geometry"]=geometry;
    Point logical=new Point{X=geometry[0]+geometry[2]/2,Y=geometry[1]+geometry[3]/2};report["logical_point"]=new int[]{logical.X,logical.Y};
    if(WindowFromPoint(logical)!=target)throw new Exception("Physical FBI logical point does not belong to exact grid");
    Point physical=logical;
    if(!LogicalToPhysicalPointForPerMonitorDPI(target,ref physical))throw new Exception("Physical FBI logical-to-physical conversion failed");
    report["physical_point"]=new int[]{physical.X,physical.Y};
    SamePhysicalGeometry(PhysicalInitialCell(main,target,pid,project,program,physicalRows,physicalRow,instance,type,expected,out fresh,expectedNames),geometry);
    if(!AreDpiAwarenessContextsEqual(GetThreadDpiAwarenessContext(),original) || !AreDpiAwarenessContextsEqual(GetWindowDpiAwarenessContext(target),targetContext))throw new Exception("Physical FBI DPI context changed before action");
    if(SetThreadDpiAwarenessContext(new IntPtr(-4))==IntPtr.Zero)throw new Exception("Cannot enter PMv2; no physical action");changedContext=true;
    if(!AreDpiAwarenessContextsEqual(GetThreadDpiAwarenessContext(),new IntPtr(-4)) || WindowFromPoint(physical)!=target || GetForegroundWindow()!=main)
     throw new Exception("Physical FBI PMv2 point owner/foreground differs");
    SamePhysicalGeometry(PhysicalInitialCell(main,target,pid,project,program,physicalRows,physicalRow,instance,type,expected,out fresh,expectedNames),geometry);
    if(!AreDpiAwarenessContextsEqual(GetWindowDpiAwarenessContext(target),targetContext))throw new Exception("Physical FBI target DPI context changed");
    var moveKeys=new Dictionary<string,object>();report["button_modifier_states_before_move"]=moveKeys;
    foreach(int key in new int[]{1,2,4,5,6,16,17,18,91,92}){
     int state=GetAsyncKeyState(key);moveKeys[key.ToString()]=state;
     if((state&0x8000)!=0)throw new Exception("Physical FBI mouse button or modifier is down before cursor movement; no move");
    }
    // One cursor movement is an explicit user-visible side effect. No restore,
    // fallback coordinate, additional click or compensating release is sent.
    report["physical_move_attempts"]=1;
    if(!SetPhysicalCursorPos(physical.X,physical.Y))throw new Exception("Physical FBI cursor move failed; never repeat");
    Point cursor;
    if(!GetPhysicalCursorPos(out cursor) || cursor.X!=physical.X || cursor.Y!=physical.Y || WindowFromPoint(physical)!=target || GetForegroundWindow()!=main)
     throw new Exception("Physical FBI real cursor/point owner/foreground changed after movement");
    SamePhysicalGeometry(PhysicalInitialCell(main,target,pid,project,program,physicalRows,physicalRow,instance,type,expected,out fresh,expectedNames),geometry);
    if(!AreDpiAwarenessContextsEqual(GetWindowDpiAwarenessContext(target),targetContext) || !AreDpiAwarenessContextsEqual(GetThreadDpiAwarenessContext(),new IntPtr(-4)))
     throw new Exception("Physical FBI target/caller DPI context changed before click");
    var keys=new Dictionary<string,object>();report["button_modifier_states"]=keys;
    foreach(int key in new int[]{1,2,4,5,6,16,17,18,91,92}){
     int state=GetAsyncKeyState(key);keys[key.ToString()]=state;
     if((state&0x8000)!=0)throw new Exception("Physical FBI mouse button or modifier is down; no click");
    }
    var inputs=new PhysicalInput[2];inputs[0].Payload.Mouse.Flags=2;inputs[1].Payload.Mouse.Flags=4;
    // No slow MSAA read occurs between this final real-pointer proof and input.
    if(!GetPhysicalCursorPos(out cursor) || cursor.X!=physical.X || cursor.Y!=physical.Y || WindowFromPoint(physical)!=target || GetForegroundWindow()!=main)
     throw new Exception("Physical FBI real pointer/owner/foreground changed immediately before SendInput");
    report["cursor_at_dispatch"]=new int[]{cursor.X,cursor.Y};report["send_input_calls"]=1;report["click_attempts"]=1;
    int inputSize=Marshal.SizeOf(typeof(PhysicalInput));report["input_structure_bytes"]=inputSize;
    uint sent=SendInput(2,inputs,inputSize);report["input_events_sent"]=(int)sent;
    report["send_input_last_error"]=Marshal.GetLastWin32Error();report["partial_input_possible"]=sent!=2;report["left_button_may_remain_down"]=sent==1;
    if(sent!=2)throw new Exception("Physical FBI SendInput partially/fully failed; inspect button state without repeating");
    PhysicalInitialGuard(main,target,pid,project,program);
   }catch(Exception error){report["stop"]=true;report["post_guard_error"]=error.Message;}
   finally{
    bool restored=!changedContext || SetThreadDpiAwarenessContext(original)!=IntPtr.Zero;
    restored=restored && AreDpiAwarenessContextsEqual(GetThreadDpiAwarenessContext(),original);
    report["context_restored"]=restored;report["final_dpi_context"]=GetThreadDpiAwarenessContext().ToInt64();
    if(!restored){report["stop"]=true;report["post_guard_error"]="Physical FBI caller DPI context restoration failed; inspect state";}
   }
   return report;
  });
 }
 [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(Point p);
 static void ClickInitialPoint(IntPtr target,Node cell,Node root,int offset,bool glyph,ref bool dispatched){
  int x,y,w,h,gx,gy,gw,gh;cell.Object.accLocation(out x,out y,out w,out h,cell.Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);
  if(!glyph)offset=w/2;
  if(offset<1 || offset>=w-1 || h<=2 || (cell.State&0x18000)!=0)throw new Exception("Initial glyph/cell offset/visibility differs");
  Point point=new Point{X=x+offset,Y=y+h/2};
  if(point.X<gx || point.X>=gx+gw || point.Y<gy+20 || point.Y>=gy+gh || WindowFromPoint(point)!=target)throw new Exception("Initial glyph point is outside exact grid");
  if(!ScreenToClient(target,ref point) || point.X<0 || point.Y<0 || point.X>32767 || point.Y>32767)throw new Exception("Initial glyph client coordinates differ");
  IntPtr pos=new IntPtr(point.X|(point.Y<<16));
  dispatched=true; // A failed post can be ambiguous. Return a receipt; never retry it.
  if(!PostMessage(target,0x201,new UIntPtr(1),pos))throw new Exception("Initial glyph down post failed");
  if(!PostMessage(target,0x202,UIntPtr.Zero,pos))throw new Exception("Initial glyph up post failed after down; inspect state without repeating");
 }
 static bool RevealInitialPoint(IntPtr target,Node cell,Node root,int glyphOffset,ref bool attempted){
  int x,y,w,h,gx,gy,gw,gh;cell.Object.accLocation(out x,out y,out w,out h,cell.Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);
  string direction=BridgeInitialGridReader.RevealDirection(new int[]{x,y,w,h},cell.State,new int[]{gx,gy,gw,gh},glyphOffset);
  if(direction=="visible")return true;
  attempted=true; // SendMessageTimeout can fail after the control consumed it.
  if(direction=="left" || direction=="right")Message(target,0x114,new UIntPtr(direction=="left"?0u:1u),IntPtr.Zero);
  else{int packed=((gx+gw/2)&0xffff)|(((gy+gh/2)&0xffff)<<16);Message(target,0x20a,new UIntPtr(direction=="up"?0x00780000u:0xff880000u),new IntPtr(packed));}
  return false;
 }
 public static object InitialStep(long mainValue,long targetValue,int pid,string project,string instance,int physicalRows,int physicalIndex,string[] expectedRoot,string[] expectedRow,string[] expectedBefore,string[] expectedAfter,string step,int glyphOffset,int targetColumn=1){
  return InvokeOwned(delegate{
   if(step!="observe" && step!="reveal_one" && step!="select_once" && step!="expand_once")throw new Exception("Unknown initial checkpoint step");
   if(targetColumn<0 || targetColumn>1 || (step=="select_once" && targetColumn!=1))throw new Exception("Initial target column must be name or initializer; leaf selection uses initializer");
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);ValidateInitial(main,target,pid,project);
   Node root=Root(target);InitialSource source=new InitialSource(root);
   string[] observed=BridgeInitialGridReader.Checkpoint(source,instance,physicalRows,physicalIndex,expectedRoot,expectedRow,expectedBefore,expectedAfter);
   if(observed[4]=="")throw new Exception("Cannot operate on a blank initial slot");
   if(step=="select_once" || step=="expand_once"){
    if(physicalIndex==0 || observed[4].IndexOfAny(new char[]{'[',']'})>=0)throw new Exception("Initial member action requires a non-array member path");
    if(step=="select_once" && (observed[1]=="..." || !(observed[2]=="BOOL" || observed[2]=="INT" || observed[2]=="DINT" || observed[2]=="REAL" || observed[2]=="BYTE" || observed[2]=="IP" || observed[2]=="STRING" || System.Text.RegularExpressions.Regex.IsMatch(observed[2],@"\ASTRING<[1-9][0-9]*>\z"))))throw new Exception("Initial selection requires an observed scalar leaf");
   }
   int column=step=="expand_once"?0:targetColumn;Node cell=source.Cell(8+physicalIndex,column);
   int rowHeight=source.RowHeight(8+physicalIndex),nameHeight=source.NameHeight(8+physicalIndex);
   int x,y,w,h,gx,gy,gw,gh;cell.Object.accLocation(out x,out y,out w,out h,cell.Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);
   int state=cell.State,sx=x+w/2,sy=y+h/2;
   if(column==0){if(glyphOffset<1 || glyphOffset>=w-1)throw new Exception("Initial glyph offset is outside fresh name cell");sx=x+glyphOffset;}
   bool visible=(state&0x18000)==0 && w>2 && h>2 && sx>=gx && sx<gx+gw && sy>=gy+20 && sy<gy+gh;
   bool selected=VisibleSelection(state,x,y,w,h,gx,gy,gw,gh),scroll=false,scrollAttempted=false,click=false;string phase="observed",guardError=null;
   try{
    ValidateInitial(main,target,pid,project);
    if(step=="reveal_one"){
     phase="scroll_attempted";
     bool revealed=RevealInitialPoint(target,cell,root,column==0?glyphOffset:-1,ref scrollAttempted);
     if(revealed)phase="visible_observed";else{scroll=true;phase="scroll_dispatched";}
    }else if(step=="select_once"){
     if(!visible)throw new Exception("Initial leaf is not visible; reveal before selection");
     if(selected)phase="already_selected_observed";
     else{ValidateInitial(main,target,pid,project);phase="selection_dispatched";ClickInitialPoint(target,cell,root,0,false,ref click);
      Stopwatch wait=Stopwatch.StartNew();do{
       ValidateInitial(main,target,pid,project);Node freshRoot=Root(target);InitialSource fresh=new InitialSource(freshRoot);
       BridgeInitialGridReader.Checkpoint(fresh,instance,physicalRows,physicalIndex,expectedRoot,expectedRow,expectedBefore,expectedAfter);
       Node selectedCell=fresh.Cell(8+physicalIndex,1);int ax,ay,aw,ah;selectedCell.Object.accLocation(out ax,out ay,out aw,out ah,selectedCell.Id);
       int fx,fy,fw,fh;freshRoot.Object.accLocation(out fx,out fy,out fw,out fh,0);
       selected=VisibleSelection(selectedCell.State,ax,ay,aw,ah,fx,fy,fw,fh);if(selected){phase="selection_verified";break;}
       System.Threading.Thread.Sleep(20);
      }while(wait.ElapsedMilliseconds<250);
     }
    }else if(step=="expand_once"){
     if(!visible)throw new Exception("Initial ancestor is not visible; reveal before expansion");
     ValidateInitial(main,target,pid,project);
     source=new InitialSource(Root(target));BridgeInitialGridReader.Checkpoint(source,instance,physicalRows,physicalIndex,expectedRoot,expectedRow,expectedBefore,expectedAfter);
     phase="expansion_dispatched";ClickInitialPoint(target,source.Cell(8+physicalIndex,0),Root(target),glyphOffset,true,ref click);selected=false;
    }
    ValidateInitial(main,target,pid,project);
    if(!click && !scroll)BridgeInitialGridReader.Checkpoint(new InitialSource(Root(target)),instance,physicalRows,physicalIndex,expectedRoot,expectedRow,expectedBefore,expectedAfter);
    ValidateInitial(main,target,pid,project);
   }catch(Exception error){if(!click && !scrollAttempted)throw;guardError=error.Message;}
   return new Dictionary<string,object>{{"schema",1},{"status","fbi_initial_step"},{"instance",instance},{"step",step},{"phase",phase},
    {"physical_data_rows",physicalRows},{"physical_index",physicalIndex},{"root_row",expectedRoot},{"observed_row",observed},
    {"row_height",rowHeight},{"name_height",nameHeight},
    {"visible_observed",visible},{"selection_verified",selected && !scroll && step!="expand_once" && guardError==null},
    {"scroll_dispatched_once",scroll},{"scroll_attempted_once",scrollAttempted},{"click_dispatched_once",click},{"needs_observe",scrollAttempted || (click && !selected) || step=="expand_once"},
    {"stop",guardError!=null},{"post_guard_error",guardError},{"cell_rect",new int[]{x,y,w,h}},{"grid_rect",new int[]{gx,gy,gw,gh}},
    {"cell_state",state},{"native_values_used",false}};
  });
 }
 static List<Dictionary<string,string>> InitialRows(IntPtr main,IntPtr target,int pid,string project,string instance){
  ValidateInitialScope(main,target,pid,project);
  Node root=Root(target);int count=root.ChildCount,offset=InitialColumns.Length;
  if(count<offset+2 || count>offset+4097)throw new Exception("Unsupported initial-value row count");
  for(int c=0;c<offset;c++)if(root.ChildAt(c).Role!=25 || root.ChildAt(c).Name!=InitialColumns[c])throw new Exception("Initial-value columns differ");
  var rows=new List<Dictionary<string,string>>();var fullNames=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
  for(int i=offset;i<count;i++){
   Node row=root.ChildAt(i);if(row.Role!=28 || row.ChildCount!=offset)throw new Exception("Initial-value row differs");
   var values=new Dictionary<string,string>();
   for(int c=0;c<offset;c++){Node cell=row.ChildAt(c);if(cell.Role!=29 || cell.Name!=InitialColumns[c])throw new Exception("Initial-value cell differs");values[InitialColumns[c]]=cell.Value;}
   if(i==offset){for(int c=0;c<offset;c++)if(values[InitialColumns[c]]!=InitialColumns[c])throw new Exception("Initial-value header differs");continue;}
   string full=values["全名"];
   if(!fullNames.Add(full) || (rows.Count==0?!String.Equals(full,instance,StringComparison.OrdinalIgnoreCase):
    !(full.StartsWith(instance+".",StringComparison.OrdinalIgnoreCase) || full.StartsWith(instance+"[",StringComparison.OrdinalIgnoreCase))))throw new Exception("Initial-value instance/member identity differs");
   rows.Add(values);
  }
  if(root.ChildCount!=count)throw new Exception("Initial-value rows changed");
  return rows;
 }
 static object InitialRun(string action,IntPtr main,IntPtr target,int pid,string project,string instance,string member,string expected){
  var rows=InitialRows(main,target,pid,project,instance);
  if(action=="instance_initial_read")return new Dictionary<string,object>{{"schema",1},{"scope","selected_instance_initial_members"},{"instance",instance},{"rows",rows}};
  if(action!="instance_initial_select")throw new Exception("Unknown initial-value action");
  int index=-1;string full=instance+"."+member;
  for(int i=1;i<rows.Count;i++)if(String.Equals(rows[i]["全名"],full,StringComparison.OrdinalIgnoreCase)){if(index!=-1)throw new Exception("Ambiguous initial-value member");index=i;}
  if(index<0 || rows[index]["初始值"]!=expected)throw new Exception("Initial-value member baseline differs or is not displayed");
  Node root=Root(target);Node cell=root.ChildAt(InitialColumns.Length+1+index).ChildAt(1);
  for(int attempt=0;attempt<64;attempt++){
   int x,y,w,h,gx,gy,gw,gh;cell.Object.accLocation(out x,out y,out w,out h,cell.Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);
   int sx=x+w/2,sy=y+h/2;
   if(w>2 && h>2 && sx>=gx && sx<gx+gw && sy>=gy+20 && sy<gy+gh && (cell.State&0x18000)==0)break;
   if(w<=2 || h<=2)throw new Exception("Initial-value column is hidden");
   if(sx<gx || sx>=gx+gw)Message(target,0x114,new UIntPtr(sx<gx?0u:1u),IntPtr.Zero);
   else{int packed=((gx+gw/2)&0xffff)|(((gy+gh/2)&0xffff)<<16);Message(target,0x20a,new UIntPtr(sy<gy+20?0x00780000u:0xff880000u),new IntPtr(packed));}
   System.Threading.Thread.Sleep(20);
   rows=InitialRows(main,target,pid,project,instance);
   if(index>=rows.Count || !String.Equals(rows[index]["全名"],full,StringComparison.OrdinalIgnoreCase) || rows[index]["初始值"]!=expected)throw new Exception("Initial-value member changed during reveal");
   root=Root(target);cell=root.ChildAt(InitialColumns.Length+1+index).ChildAt(1);
  }
  Click(target,cell,false);
  WaitForSelection(delegate{
   var current=InitialRows(main,target,pid,project,instance);
   if(index>=current.Count || !String.Equals(current[index]["全名"],full,StringComparison.OrdinalIgnoreCase) || current[index]["初始值"]!=expected)throw new Exception("Initial-value member changed after selection");
   Node fresh=Root(target).ChildAt(InitialColumns.Length+1+index).ChildAt(1);
   return (fresh.State&2)!=0;
  },4000);
  return "initial_member_selection_verified";
 }
 public static object ReadInstancePage(long mainValue,long targetValue,int pid,string project,string program,int offset,int limit){
  return InvokeOwned(delegate{return ReadInstancePageCore(mainValue,targetValue,pid,project,program,offset,limit);});
 }
 static object ReadInstancePageCore(long mainValue,long targetValue,int pid,string project,string program,int offset,int limit){
  IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);
  Validate(main,target,pid,project,program,false);
  object result=BridgeGridReader.ReadInstancePage(new GridSource(Root(target)),offset,limit);
  Validate(main,target,pid,project,program,false);return result;
 }
 public static object ReadGridDiagnosticPage(long mainValue,long targetValue,int pid,string project,string program,int offset,int limit){
  return InvokeOwned(delegate{
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);
   Validate(main,target,pid,project,program,false);
  object result=BridgeGridReader.ReadDiagnosticPage(new GridSource(Root(target),32),offset,limit);
   Validate(main,target,pid,project,program,false);return result;
  });
 }
 static void CleanRootPreparation(IntPtr main,IntPtr target,int pid,string project,string program){
  Validate(main,target,pid,project,program,false);
  for(IntPtr h=GetParent(target);h!=IntPtr.Zero && h!=main;h=GetParent(h))
   if(Class(GetParent(h))=="MDIClient" && Text(h)!=program)throw new Exception("Root field preparation requires a clean target document");
 }
 static int[] ViewportLocation(Node node){
  int x,y,w,h;node.Object.accLocation(out x,out y,out w,out h,node.Id);
  return new int[]{x,y,w,h};
 }
 public static object RefreshInsertedGridViewport(long mainValue,long targetValue,int pid,string project,string program,
   int insertedRow,int physicalRows,string insertedName){
  return InvokeOwned(delegate{return WarmGridViewport(new IntPtr(mainValue),new IntPtr(targetValue),pid,project,program,
    insertedRow,physicalRows,insertedName);});
 }
 static object WarmGridViewport(IntPtr main,IntPtr target,int pid,string project,string program,
   int insertedRow=0,int physicalRows=0,string insertedName=null){
  Action guard=delegate{
   if(insertedRow==0)CleanRootPreparation(main,target,pid,project,program);
   else{
    Validate(main,target,pid,project,program,false);
    IntPtr document=GetParent(target);
    while(document!=IntPtr.Zero && document!=main && Class(GetParent(document))!="MDIClient")document=GetParent(document);
    if(document==IntPtr.Zero || document==main ||
      (Text(document)!=program+"*" && Text(document)!=program+" *"))
     throw new Exception("Inserted GVT position refresh requires the exact dirty document");
   }
   AssertNoInitialEditor(target);
  };
  guard();
  Node grid=Root(target);var source=new GridSource(grid);var probe=new BridgeGridReader.ViewportProbe(source);
  string[] fullNames;
  int[] roots=probe.Observe(out fullNames);
  if(insertedRow!=0 && (insertedRow<1 || insertedRow>=fullNames.Length-1 || fullNames.Length!=physicalRows ||
    Array.IndexOf(roots,insertedRow)<0 || fullNames[insertedRow]!=insertedName))
   throw new Exception("Inserted GVT position or declaration count changed");
  var names=new List<string>();foreach(int row in roots)names.Add(fullNames[row]);
  var timer=Stopwatch.StartNew();int scrolls=0,remainingRow=0;
  foreach(int row in roots){
   while(true){
    guard();
    bool needed;
    var address=probe.Cell(row,fullNames,names,out needed,insertedRow);
    if(!needed)break;
    remainingRow=row;
    if(scrolls>=12 || timer.ElapsedMilliseconds>=14000)break;
    Node cell=source.Cell(address.DisplayChild,address.Column);
    int[] before=ViewportLocation(cell);
    if(RevealStep(target,cell,grid,insertedRow>0)){
     throw new Exception("Visible GVT root fields still unavailable after scroll: "+fullNames[row]);
    }
    scrolls++;
    bool progressed=false;
    for(int check=0;check<6;check++){
     System.Threading.Thread.Sleep(55);
     guard();
     grid=Root(target);source=new GridSource(grid);probe=new BridgeGridReader.ViewportProbe(source);
     address=probe.Cell(row,fullNames,names,out needed,insertedRow);
     int[] after=ViewportLocation(source.Cell(address.DisplayChild,address.Column));
     if(!needed || before[0]!=after[0] || before[1]!=after[1]){progressed=true;break;}
    }
    if(!progressed)throw new Exception("Ordinary GVT scroll did not move or materialize the verified root: "+fullNames[row]);
    remainingRow=0;
   }
   if(remainingRow!=0)break;
  }
  guard();
  string[] afterNames;probe.Observe(out afterNames);
  if(fullNames.Length!=afterNames.Length)throw new Exception("GVT physical row count changed during viewport preparation");
  for(int i=0;i<fullNames.Length;i++)if(fullNames[i]!=afterNames[i])throw new Exception("GVT full-name order changed during viewport preparation");
  return new Dictionary<string,object>{{"status","gvt_viewport_observed"},{"physical_full_names",afterNames},
   {"scroll_dispatches",scrolls},{"remaining_row",remainingRow},{"all_roots_materialized",remainingRow==0},
   {"native_values_used",false},{"selection_dispatched",false}};
 }
 public static object PrepareGridRootStep(long mainValue,long targetValue,int pid,string project,string program,int physicalRows,int physicalRow,string[] expectedRow,string beforeFull,string afterFull,string step,int[] knownOtherIds){
  return InvokeOwned(delegate{
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);
   CleanRootPreparation(main,target,pid,project,program);
   if(expectedRow==null || expectedRow.Length!=18 || knownOtherIds==null || (step!="observe" && step!="reveal_one" && step!="select_once"))
    throw new Exception("Root step requires complete actual checkpoint, known other IDs and explicit observe/reveal_one/select_once");
   var ids=new HashSet<int>();foreach(int id in knownOtherIds)if(id<=0 || !ids.Add(id))throw new Exception("Known other root IDs are invalid or duplicated");
   string[] observed;Node root=Root(target);GridSource source=new GridSource(root);
   BridgeGridReader.CellAddress address=BridgeGridReader.PhysicalRoot(source,physicalRows,physicalRow,expectedRow,beforeFull,afterFull,false,out observed);
   int actualId;if(observed[11]!="" && Int32.TryParse(observed[11],out actualId) && ids.Contains(actualId))throw new Exception("Actual target root ID conflicts with a frozen nonempty other-root ID");
   Node cell=source.Cell(address.DisplayChild,address.Column);
   int x,y,w,h,gx,gy,gw,gh;cell.Object.accLocation(out x,out y,out w,out h,cell.Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);
   int state=cell.State,sx=x+w/2,sy=y+h/2;
   bool visible=(state&0x18000)==0 && w>2 && h>2 && sx>=gx && sx<gx+gw && sy>=gy+20 && sy<gy+gh;
   bool selected=VisibleSelection(state,x,y,w,h,gx,gy,gw,gh),scroll=false,click=false;
   string phase="observed";
   if(step=="reveal_one"){
    if(RevealStep(target,cell,root))phase="visible_observed";
    else{scroll=true;phase="scroll_dispatched";}
   }else if(step=="select_once"){
    if(!visible)throw new Exception("Physical root name cell is not visible; observe/reveal before selecting");
    if(selected)phase="already_selected_observed";
    else{CleanRootPreparation(main,target,pid,project,program);Click(target,cell,false);click=true;phase="selection_dispatched";}
   }
   string guardError=null;try{CleanRootPreparation(main,target,pid,project,program);}catch(Exception error){guardError=error.Message;}
   var materialized=new List<object>();for(int c=0;c<observed.Length;c++)if(String.IsNullOrEmpty(expectedRow[c]) && observed[c]!="")
    materialized.Add(new Dictionary<string,object>{{"column",c},{"before",expectedRow[c]??""},{"after",observed[c]}});
   bool complete=observed[0]!="" && observed[1]==observed[17] && observed[2]!="" && observed[5]!="" && observed[6]!="" && observed[10]!="" && observed[11]!="";
   return new Dictionary<string,object>{{"status","physical_root_preparation_step"},{"phase",phase},{"step",step},
    {"physical_row",physicalRow},{"physical_rows",physicalRows},{"full_name",observed[17]},
    {"observed_row",observed},{"materialized_fields",materialized},{"complete_root_fields",complete},
    {"visible_observed",visible},{"selection_verified",selected && !click && !scroll},
    {"scroll_dispatched_once",scroll},{"selection_dispatched_once",click},{"needs_observe",scroll || click},
    {"global_preorder_verified",false},{"preorder_scope","caller complete stable physical matrix checkpoint; final full reader must verify all roots"},
    {"known_id_conflicts_checked",true},{"nonempty_fields_preserved",true},{"native_values_used",false},
    {"cell_rect",new int[]{x,y,w,h}},{"grid_rect",new int[]{gx,gy,gw,gh}},{"cell_state",state},
    {"stop",guardError!=null},{"post_guard_error",guardError},
    {"scope","one bounded observe, scroll or name selection; no F2, value write, save or implicit repeat"}};
  });
 }
 public static object PrepareGridCellStep(long mainValue,long targetValue,int pid,string project,string program,int physicalRows,int sourceRow,int displayRow,int column,string[] sourceExpected,string[] displayExpected,string beforeFull,string afterFull,string variable,string expected,bool spare,string step){
  return InvokeOwned(delegate{
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);
   Validate(main,target,pid,project,program,false);
   if(step!="observe" && step!="reveal_one" && step!="select_once")throw new Exception("Expected one explicit cell checkpoint step");
   Node root=Root(target);bool large=root.ChildCount>BridgeGridReader.LargeGridChildren;
   GridSource source=large?new GridSource(root,32):new GridSource(root);string[] sourceObserved,displayObserved;
   BridgeGridReader.CellAddress address=BridgeGridReader.CellCheckpoint(source,physicalRows,sourceRow,displayRow,column,sourceExpected,displayExpected,beforeFull,afterFull,variable,expected,spare,out sourceObserved,out displayObserved);
   Node cell=source.Cell(address.DisplayChild,address.Column);
   int x,y,w,h,gx,gy,gw,gh;cell.Object.accLocation(out x,out y,out w,out h,cell.Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);
   int state=cell.State,sx=x+w/2,sy=y+h/2;
   bool visible=(state&0x18000)==0 && w>2 && h>2 && sx>=gx && sx<gx+gw && sy>=gy+20 && sy<gy+gh;
   bool selected=VisibleSelection(state,x,y,w,h,gx,gy,gw,gh),scroll=false,click=false;string phase="observed";
   if(step=="reveal_one"){
    if(RevealStep(target,cell,root,large))phase="visible_observed";
    else{scroll=true;phase="scroll_dispatched";}
   }else if(step=="select_once"){
    if(!visible)throw new Exception("Checkpoint cell is not visible; reveal before selecting");
    if(selected)phase="already_selected_observed";
    else{Validate(main,target,pid,project,program,false);Click(target,cell,false);click=true;phase="selection_dispatched";}
   }
   string guardError=null;try{Validate(main,target,pid,project,program,false);}catch(Exception error){guardError=error.Message;}
   return new Dictionary<string,object>{{"status","grid_cell_checkpoint_step"},{"phase",phase},{"step",step},
    {"physical_rows",physicalRows},{"source_row",sourceRow},{"display_row",displayRow},{"column_index",column},
    {"source_values",sourceObserved},{"display_values",displayObserved},{"variable",variable},{"expected",expected},{"spare",spare},
    {"visible_observed",visible},{"selection_verified",selected && !click && !scroll},
    {"scroll_dispatched_once",scroll},{"selection_dispatched_once",click},{"needs_observe",scroll || click},
    {"cell_rect",new int[]{x,y,w,h}},{"grid_rect",new int[]{gx,gy,gw,gh}},{"cell_state",state},
    {"global_preorder_verified",false},{"native_values_used",false},{"stop",guardError!=null},{"post_guard_error",guardError},
    {"scope","bounded cell from caller verified complete frame; exact source/display fields; no F2, value write, save or implicit retry"}};
  });
 }
 public static object ReadGvtNamePage(long mainValue,long targetValue,int pid,string project,string program,int offset,int limit){
  return InvokeOwned(delegate{
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);
   Validate(main,target,pid,project,program,false);
   object page=BridgeGridReader.ReadGvtNamePage(new GridSource(Root(target),128),offset,limit);
   Validate(main,target,pid,project,program,false);return page;
  });
 }
 static int[] GvtVerticalScroll(IntPtr target){
  var info=new ScrollInfo{Size=(uint)Marshal.SizeOf(typeof(ScrollInfo)),Mask=7};
  return GetScrollInfo(target,1,ref info)?new int[]{info.Min,info.Max,checked((int)info.Page),info.Position}:null;
 }

 [DllImport("user32.dll")] static extern IntPtr GetDC(IntPtr hwnd);
 [DllImport("user32.dll")] static extern int ReleaseDC(IntPtr hwnd,IntPtr dc);
 [DllImport("gdi32.dll")] static extern uint GetPixel(IntPtr dc,int x,int y);

 static int GvtBranchGlyphOffset(IntPtr target,int[] rect,bool expand){
  // Locate the observed VSFlexGrid 9x9 branch box in this exact row. Deep
  // descendants can shift less than the legacy name-column indent estimate.
  var center=new Point{X=rect[0],Y=rect[1]+rect[3]/2};
  if(!ScreenToClient(target,ref center))throw new Exception("Cannot map the GVT branch row to its client");
  IntPtr dc=GetDC(target);
  if(dc==IntPtr.Zero)throw new Exception("Cannot inspect the GVT branch glyph");
  try{
   const uint border=0x919191,bar=0xa7634b,stem=0x724229;
   int found=-1;
   for(int x=center.X+4;x<center.X+rect[2]-4;x++){
    for(int top=center.Y-6;top<=center.Y-2;top++){
     if(GetPixel(dc,x,top)!=border || GetPixel(dc,x,top+8)!=border ||
        GetPixel(dc,x-4,top+4)!=border || GetPixel(dc,x+4,top+4)!=border ||
        GetPixel(dc,x-2,top+4)!=bar || GetPixel(dc,x,top+4)!=bar || GetPixel(dc,x+2,top+4)!=bar)continue;
     bool hasStem=GetPixel(dc,x,top+2)==stem && GetPixel(dc,x,top+6)==stem;
     if(hasStem!=expand)throw new Exception("GVT branch glyph shows the opposite expansion state");
     if(found>=0)throw new Exception("GVT branch glyph is ambiguous in the checked row");
     found=x-center.X;
    }
   }
   return found;
  }finally{ReleaseDC(target,dc);}
 }

 public static object GvtMemberStep(long mainValue,long targetValue,int pid,string project,string program,
   int physicalRows,int rootRow,int row,int column,string variable,string dataType,string fullName,string beforeFull,
   string afterFull,string[] expected,string step,int glyphOffset){
  return InvokeOwned(delegate{
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);
   Validate(main,target,pid,project,program,false);AssertNoInitialEditor(target);
   bool toggle=step=="expand_once" || step=="collapse_once";
   if(step!="observe" && step!="reveal_one" && step!="select_once" && !toggle)
    throw new Exception("Unknown GVT member checkpoint step");
   if((step=="select_once" && column!=4) || (toggle && column!=1) ||
      (column==1 && (glyphOffset<8 || glyphOffset>104 || (glyphOffset-8)%16!=0)))
    throw new Exception("Unsupported GVT member checkpoint action or glyph");
   Node grid=Root(target);var source=new GridSource(grid,64);string[] observed;
   var address=BridgeGridReader.GvtMemberCheckpoint(source,physicalRows,rootRow,row,column,variable,dataType,
    fullName,beforeFull,afterFull,expected,out observed);
   Node cell=source.Cell(address.DisplayChild,column);
   int[] rect=ViewportLocation(cell),bounds=ViewportLocation(grid);
   int glyph=column==1?glyphOffset:rect[2]/2;
   int x=rect[0]+glyph,y=rect[1]+rect[3]/2;
   int state=cell.State;int[] nameRect=ViewportLocation(source.Cell(address.DisplayChild,1));
   int[] verticalScroll=GvtVerticalScroll(target);
   bool visible=(state&0x18000)==0 && rect[2]>2 && rect[3]>2 && glyph>0 && glyph<rect[2]-1 &&
    x>=bounds[0] && x<bounds[0]+bounds[2] && y>=bounds[1]+20 && y<bounds[1]+bounds[3];
   bool selected=VisibleSelection(state,rect[0],rect[1],rect[2],rect[3],bounds[0],bounds[1],bounds[2],bounds[3]);
   bool scroll=false,scrollAttempted=false,click=false;string stop=null;int actualGlyph=-1;
   try{
    Validate(main,target,pid,project,program,false);
    if(step=="reveal_one" && !visible){
     if(nameRect[3]<=2)throw new Exception("The GVT member is still a collapsed row placeholder");
     scroll=!RevealInitialPoint(target,cell,grid,column==1?glyphOffset:-1,ref scrollAttempted);
    }
    else if(toggle || (step=="select_once" && !selected)){
     if(!visible)throw new Exception("GVT member checkpoint is outside the current viewport");
     if(toggle){
      actualGlyph=GvtBranchGlyphOffset(target,rect,step=="expand_once");
      if(actualGlyph<0 && glyphOffset>=56)throw new Exception("Cannot verify the deep GVT branch glyph in this row");
     }
     ClickInitialPoint(target,cell,grid,actualGlyph>=0?actualGlyph:glyphOffset,toggle,ref click);
    }
    Validate(main,target,pid,project,program,false);
   }catch(Exception error){if(!click && !scrollAttempted)throw;stop=error.Message;}
   return new Dictionary<string,object>{{"status","gvt_member_step"},{"step",step},{"physical_rows",physicalRows},
    {"root_row",rootRow},{"row",row},{"full_name",fullName},{"observed_row",observed},{"cell_rect",rect},
    {"grid_rect",bounds},{"name_rect",nameRect},{"vertical_scroll",verticalScroll},{"visible",visible},
    {"selected",selected&&!click&&!scroll},{"scroll_dispatched",scroll},
    {"click_dispatched",click},{"glyph_offset",actualGlyph>=0?actualGlyph:glyphOffset},
    {"glyph_verified",actualGlyph>=0},{"stop",stop}};
  });
 }

 public static object GvtNameSelection(long mainValue,long targetValue,int pid,string project,string program,
   int rows,int row,string variable,string beforeFull,string afterFull,string step){
  return InvokeOwned(delegate{
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);
   if(step=="materialize" || step=="edit_materialize")
    return MaterializeGvtRoot(main,target,pid,project,program,rows,row,variable,beforeFull,afterFull,step=="edit_materialize");
   CleanRootPreparation(main,target,pid,project,program);AssertNoInitialEditor(target);
   if(step!="observe" && step!="reveal" && step!="select")throw new Exception("Invalid GVT name navigation step");
   Node root=Root(target);var source=new GridSource(root,128);string[] observed;
   var expected=new string[18];expected[17]=variable;
   var address=BridgeGridReader.PhysicalRoot(source,rows,row,expected,beforeFull,afterFull,false,out observed);
   Node cell=source.Cell(address.DisplayChild,address.Column);
   int x,y,w,h,gx,gy,gw,gh;cell.Object.accLocation(out x,out y,out w,out h,cell.Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);
   int state=cell.State,sx=x+w/2,sy=y+h/2;
   bool visible=(state&0x18000)==0 && w>2 && h>2 && sx>=gx && sx<gx+gw && sy>=gy+20 && sy<gy+gh;
   bool selected=observed[1]==variable && VisibleSelection(state,x,y,w,h,gx,gy,gw,gh);
   bool dispatched=false;
   if(step=="reveal" && !visible)dispatched=!RevealStep(target,cell,root,true);
   if(step=="select" && !selected){
    if(!visible || observed[1]!=variable)throw new Exception("Exact GVT name cell is not visible and materialized");
    CleanRootPreparation(main,target,pid,project,program);Click(target,cell,false);dispatched=true;
   }
   CleanRootPreparation(main,target,pid,project,program);AssertNoInitialEditor(target);
   return new Dictionary<string,object>{{"status","gvt_name_selection"},{"step",step},{"row",row},{"physical_rows",rows},
    {"name",variable},{"values",observed},{"visible",visible},{"selected",selected&&!dispatched},{"dispatched",dispatched},
    {"cell_rect",new int[]{x,y,w,h}},{"grid_rect",new int[]{gx,gy,gw,gh}}};
  });
 }
 static object MaterializeGvtRoot(IntPtr main,IntPtr target,int pid,string project,string program,
   int rows,int row,string variable,string beforeFull,string afterFull,bool editing){
  var timer=Stopwatch.StartNew();int scrolls=0;string[] previous=null;
  var expected=new string[18];expected[17]=variable;
  Action guard=delegate{
   if(editing)Validate(main,target,pid,project,program,false);
   else CleanRootPreparation(main,target,pid,project,program);
   AssertNoInitialEditor(target);
  };
  if(editing){
   guard();var neighbours=BridgeGridReader.GvtRootNeighbours(new GridSource(Root(target),32),rows,row,variable);
   beforeFull=neighbours[0];afterFull=neighbours[1];
  }
  while(timer.ElapsedMilliseconds<16000 && scrolls<=20){
   guard();
   Node root=Root(target);var source=new GridSource(root,32);string[] values;
   var address=BridgeGridReader.PhysicalRoot(source,rows,row,expected,beforeFull,afterFull,false,out values);
   if(values[1]==variable && values[10]!="" && values[11]!=""){
    if(previous!=null){
     for(int c=0;c<12;c++)if(previous[c]!=values[c])throw new Exception("Materialized GVT declaration changed at column "+c);
     guard();
     return new Dictionary<string,object>{{"status","gvt_root_fields_observed"},{"physical_rows",rows},
      {"row",row},{"name",variable},{"values",values},{"scroll_dispatches",scrolls},{"selection_dispatched",false},
      {"before_full_name",beforeFull},{"after_full_name",afterFull}};
    }
    previous=values;
   }else{
    if(previous!=null)throw new Exception("GVT fields disappeared during observation: "+variable);
    if(scrolls==20 || RevealStep(target,source.Cell(address.DisplayChild,address.Column),root,true)){
     System.Threading.Thread.Sleep(150);
     root=Root(target);source=new GridSource(root,32);
     BridgeGridReader.PhysicalRoot(source,rows,row,expected,beforeFull,afterFull,false,out values);
     if(values[1]!=variable || values[10]=="" || values[11]=="")
      throw new Exception("GVT root fields are still unavailable at the materialized row: "+variable);
     previous=values;
    }else scrolls++;
   }
   System.Threading.Thread.Sleep(50);
  }
  throw new Exception("Bounded GVT root materialization did not complete: "+variable);
 }
 public static object ReadGvtMoveFrame(long mainValue,long targetValue,int pid,string project,string program,
                                      bool saved,bool editFields,string[] removedFields){
  return InvokeOwned(delegate{
   IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);
   Validate(main,target,pid,project,program,false);
   IntPtr document=GetParent(target);
   while(document!=IntPtr.Zero && document!=main && Class(GetParent(document))!="MDIClient")document=GetParent(document);
   string title=document==IntPtr.Zero?"":Text(document);
   bool expected=saved?title==program:title==program+"*" || title==program+" *";
   if(document==main || !expected)
    throw new Exception("GVT move readback requires the exact table and expected save state");
   AssertNoInitialEditor(target);
   object result=BridgeGridReader.ReadHybridFrame(new GridSource(Root(target)),editFields,true,removedFields,!saved);
   Validate(main,target,pid,project,program,false);return result;
  });
 }
 public static object Run(string action,long mainValue,long targetValue,int pid,string project,string program,string variable,string column,string expected){
  return InvokeOwned(delegate{return RunCore(action,mainValue,targetValue,pid,project,program,variable,column,expected);});
 }
 static object RunCore(string action,long mainValue,long targetValue,int pid,string project,string program,string variable,string column,string expected){
  IntPtr main=new IntPtr(mainValue),target=new IntPtr(targetValue);bool keyboardContext=action=="tree_context_keyboard";
  bool gvtContext=action=="tree_gvt_context";
  if(action=="instance_initial_read" || action=="instance_initial_select")return InitialRun(action,main,target,pid,project,variable,column,expected);
  bool tree=action=="open" || action=="tree_context" || keyboardContext || gvtContext || action=="tree_nodes" || action=="tree_inventory" || action=="tree_item_bounds";
  Validate(main,target,pid,project,program,tree);Node root=Root(target);
  if(action=="device_comment_read" || action=="device_comment_select" || action=="device_comment_finish")
   return DeviceComment(action,main,target,pid,project,program,variable,column,expected);
  if(action=="grid_columns"){
   var columns=new List<string>();
   if(root.ChildCount<2 || root.ChildCount>10000)throw new Exception("Unsupported grid size");
   for(int i=0;i<root.ChildCount && root.ChildAt(i).Role==25;i++){
    if(columns.Count>=32)throw new Exception("Too many grid columns");columns.Add(root.ChildAt(i).Name);
   }
   Validate(main,target,pid,project,program,false);
   return new Dictionary<string,object>{{"columns",columns},{"accessible_children",root.ChildCount}};
  }
  if(action=="grid_warm_viewport")return WarmGridViewport(main,target,pid,project,program);
  if(action=="grid_flat_declarations"){
   object result=BridgeGridReader.ReadFlatDeclarations(new GridSource(root,32));
   Validate(main,target,pid,project,program,false);return result;
  }
  if(action=="grid_gvt_rename_roots"){
   AssertNoInitialEditor(target);
   object result=BridgeGridReader.ReadGvtRenameRoots(new GridSource(root,32));
   Validate(main,target,pid,project,program,false);return result;
  }
  if(action=="grid" || action=="grid_display" || action=="grid_root_inventory" || action=="grid_hybrid_frame" || action=="grid_after_field_edit"){
   object result=action=="grid"?BridgeGridReader.ReadInteractive(root.ChildCount>BridgeGridReader.LargeGridChildren?new GridSource(root,32):new GridSource(root)):
    action=="grid_after_field_edit"?BridgeGridReader.ReadHybridFrame(new GridSource(root),true):
    action=="grid_hybrid_frame"?BridgeGridReader.ReadHybridFrame(new GridSource(root)):
    action=="grid_root_inventory"?BridgeGridReader.ReadRootInventory(new GridSource(root)):BridgeGridReader.ReadDisplayed(new GridSource(root));
   Validate(main,target,pid,project,program,false);return result;
  }
  if(action=="tree_nodes"){
   var names=new List<string>();int count=0;CollectTreeNames(root,names,0,ref count);return names;
  }
  if(action=="tree_item_bounds"){
   int id;if(!Int32.TryParse(variable,out id) || id<=0)throw new Exception("Expected an observed project-tree item identity");
   Node item=new Node(root.Object,id);
   if(item.Name!=program || item.Role!=36)throw new Exception("Project-tree item identity changed");
   int x,y,w,h;item.Object.accLocation(out x,out y,out w,out h,item.Id);
   if(w<=2 || h<=2 || (item.State&0x18000)!=0)throw new Exception("Project-tree item is offscreen");
   object hit=Own(root.Object.accHitTest(x+Math.Min(w/2,24),y+h/2));
   if(!(hit is int) || (int)hit!=id)throw new Exception("Project-tree geometry hit another item");
   Validate(main,target,pid,project,program,true);
   return new Dictionary<string,int>{{"accessibility_id",id},{"x",x},{"y",y},{"width",w},{"height",h}};
  }
  if(action=="tree_inventory"){
   ulong before=Message(target,0x1105,UIntPtr.Zero,IntPtr.Zero).ToUInt64();
   if(before>10000)throw new Exception("Project tree item count exceeds bounds");
   var nodes=new List<object>();var seen=new HashSet<ulong>();
   InventoryTreeItems(target,root,Message(target,0x110a,UIntPtr.Zero,IntPtr.Zero),UIntPtr.Zero,-1,0,nodes,seen);
   Validate(main,target,pid,project,program,true);
   ulong after=Message(target,0x1105,UIntPtr.Zero,IntPtr.Zero).ToUInt64();
   if(before!=after || before!=(ulong)nodes.Count)throw new Exception("Project tree enumeration is incomplete or changed");
   return new Dictionary<string,object>{{"profile","native-tree-items-msaa-v1"},{"complete",true},{"node_count",nodes.Count},{"tree_count_before",before},{"tree_count_after",after},{"includes_collapsed_items",true},{"atomic_snapshot",false},{"nodes",nodes}};
  }
  if(action=="open" || action=="tree_context" || keyboardContext || gvtContext){
   if(gvtContext && program!="全局变量" && !System.Text.RegularExpressions.Regex.IsMatch(program,@"\A变量表_[1-9][0-9]{0,8}\z"))throw new Exception("Unsupported global table context target");
   if((action=="tree_context" || keyboardContext) && program!="程序块" && program!="功能块" && program!="数据类型" && program!="全局变量表" && program!="功能块(FB)" && program!="函数(FC)" && program!="结构体" && program!="软元件表" && program!="功能块实例")throw new Exception("Unsupported creation category");
   List<Node> found=new List<Node>();int count=0;TreeFind(root,program,found,0,ref count);
   if(found.Count!=1)throw new Exception("Expected one exact program tree node; found "+found.Count);
   if((int)found[0].Id<=0)throw new Exception("Unsupported tree item identity");
   UIntPtr item=Message(target,0x112a,new UIntPtr((uint)(int)found[0].Id),IntPtr.Zero);
   if(item==UIntPtr.Zero)throw new Exception("Cannot map tree item identity");
   Message(target,0x1114,UIntPtr.Zero,new IntPtr(unchecked((long)item.ToUInt64())));
   UIntPtr selected=Message(target,0x110b,new UIntPtr(9),new IntPtr(unchecked((long)item.ToUInt64())));
   Validate(main,target,pid,project,program,true);
   if(keyboardContext){
    // Selection can be vetoed by TVN_SELCHANGING. Prove the current caret
    // and fresh MSAA identity before requesting a keyboard context menu.
    if(selected==UIntPtr.Zero)throw new Exception("Creation category selection was rejected");
    if(Message(target,0x110a,new UIntPtr(9),IntPtr.Zero)!=item)throw new Exception("Creation category caret differs");
    UIntPtr accessibleId=Message(target,0x112b,item,IntPtr.Zero);
    ulong id=accessibleId.ToUInt64();
    if(id==0 || id>Int32.MaxValue || id!=(uint)(int)found[0].Id)throw new Exception("Creation category accessibility identity changed");
    Node fresh=new Node(Root(target).Object,(int)id);
    if(fresh.Name!=program || (fresh.State&2)==0)throw new Exception("Creation category name/selection readback differs");
    Validate(main,target,pid,project,program,true);
    if(Message(target,0x110a,new UIntPtr(9),IntPtr.Zero)!=item)throw new Exception("Creation category caret changed before context request");
    if(!PostMessage(target,0x007b,new UIntPtr(unchecked((ulong)target.ToInt64())),new IntPtr(-1)))throw new Exception("Keyboard category context request failed");
    return "context_posted";
   }
   if(action=="open"){Click(target,found[0],true);return "open_posted";}
   int x,y,w,h;found[0].Object.accLocation(out x,out y,out w,out h,found[0].Id);
   if(w<=2 || h<=2 || (found[0].State&0x18000)!=0)throw new Exception("Creation category is offscreen");
   Point point=new Point{X=x+w/2,Y=y+h/2};
   if(!ScreenToClient(target,ref point) || point.X<0 || point.Y<0 || point.X>32767 || point.Y>32767)throw new Exception("Invalid category geometry");
   IntPtr position=new IntPtr(point.X|(point.Y<<16));
   if(!PostMessage(target,0x204,new UIntPtr(2),position) || !PostMessage(target,0x205,UIntPtr.Zero,position))throw new Exception("Category context click failed");
   return "context_posted";
  }
  if(action=="select_verified_cell"){
   Node visible=RevealCell(target,variable,column,expected,()=>Validate(main,target,pid,project,program,false));
   Validate(main,target,pid,project,program,false);
   Click(target,visible,false);
   WaitForSelection(delegate{
    // Fresh lookup after the posted click: no reuse of the selection/value
    // snapshot from before the UI processed that click.
    Validate(main,target,pid,project,program,false);
    BridgeGridReader.CellAddress address;Node currentRoot=Root(target);
    List<Node> cells=FindCells(currentRoot,variable,column,expected,out address);
    if(cells.Count!=1)throw new Exception("Cell baseline/identity mismatch");
    int state=cells[0].State;
    int x,y,w,h,gx,gy,gw,gh;
    cells[0].Object.accLocation(out x,out y,out w,out h,cells[0].Id);
    currentRoot.Object.accLocation(out gx,out gy,out gw,out gh,0);
    if(VisibleSelection(state,x,y,w,h,gx,gy,gw,gh)){
     Validate(main,target,pid,project,program,false);return true;
    }
    return false;
   },4000);
   return "selection_verified";
  }
  if(action=="select_cell" || action=="check_cell" || action=="cell_info"){
   if(action=="select_cell"){
    Node visible=RevealCell(target,variable,column,expected,()=>Validate(main,target,pid,project,program,false));
    Validate(main,target,pid,project,program,false);Click(target,visible,false);return "selection_posted";
   }
   BridgeGridReader.CellAddress address;List<Node> cells=FindCells(root,variable,column,expected,out address);
   if(cells.Count!=1)throw new Exception("Cell baseline/identity mismatch");
   if(action=="cell_info"){
    int x,y,w,h,gx,gy,gw,gh;cells[0].Object.accLocation(out x,out y,out w,out h,cells[0].Id);root.Object.accLocation(out gx,out gy,out gw,out gh,0);
    Node row=root.ChildAt(address.Child);int rx,ry,rw,rh;row.Object.accLocation(out rx,out ry,out rw,out rh,row.Id);
    return new Dictionary<string,object>{{"state",cells[0].State},{"rect",new int[]{x,y,w,h}},{"grid",new int[]{gx,gy,gw,gh}},
      {"row_rect",new int[]{rx,ry,rw,rh}},{"row_state",row.State},{"child_index",address.Child},{"display_child_index",address.DisplayChild},{"column_index",address.Column},
      {"logical_value",row.ChildAt(address.Column).Value},{"display_value",cells[0].Value},
      {"display_name",root.ChildAt(address.DisplayChild).ChildAt(address.KeyColumn).Value}};
   }
   if((cells[0].State&2)==0)throw new Exception("Requested cell is not actually selected");
   return "selection_verified";
  }
  throw new Exception("Unknown accessibility action");
 }
}
